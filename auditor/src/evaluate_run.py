"""Offline public-development scoring. This process alone opens reference labels."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent
PACK_NAME = "O2_AI商品审核官_资料包"
PACK = (Path(os.environ["AUDIT_REFERENCE_PACK"]).resolve() if "AUDIT_REFERENCE_PACK" in os.environ
        else ROOT.parent / "contest")
DEV = PACK / "03_公开开发集"
ANNOTATIONS = DEV / "标注样例"
sys.path.insert(0, str(PACK / "02_协议与评分" / "校验工具"))

from contracts import annotation_errors, iou, prediction_errors, read_rows
from normalization import annotation_values_equal
from quality import index_inputs, metric, score_annotations


def decisive_evidence_checks(references, rows_by_id, outcomes, reviews):
    """Report evidence of label-correct outputs independently from the official metric."""
    cases = {}
    for ref in references:
        uid = ref["audit_unit_id"]
        row = rows_by_id.get(uid, {})
        if (outcomes[uid] in {"missing", "invalid", "error"}
                or row.get("execution_status") != "completed" or row.get("label") != ref["label"]):
            continue
        cases[uid] = {"audit_unit_id": uid, "rule_id": ref["rule_id"], "rule_version": ref["rule_version"],
                      "label": row["label"], "trace_id": row["trace_id"],
                      "status": "pending", "reason": None}
    seen = set()
    for review in reviews:
        uid = review["audit_unit_id"]
        if (uid not in cases or uid in seen or review["trace_id"] != cases[uid]["trace_id"]
                or review["status"] not in {"supported", "incorrect"}
                or not isinstance(review["reason"], str) or not review["reason"].strip()):
            raise ValueError(f"Invalid or stale decisive-evidence review for {uid}")
        seen.add(uid)
        cases[uid].update(status=review["status"], reason=review["reason"])
    return {
        "label_correct": len(cases),
        "reviewed": len(seen),
        "label_correct_decisive_evidence_incorrect": [item for item in cases.values() if item["status"] == "incorrect"],
        "pending_ids": [uid for uid, item in cases.items() if item["status"] == "pending"],
        "cases": list(cases.values()),
    }


def annotation_checks(gold, targets, predictions, tasks):
    targets = {target["annotation_id"]: target for target in targets}
    grouped = {}
    for row in predictions:
        if isinstance(row, dict):
            grouped.setdefault(row.get("annotation_id"), []).append(row)
    if set(targets) != {row["annotation_id"] for row in gold}:
        raise ValueError("Annotation reference coverage differs from the planned target set")
    detail = []
    for ref in gold:
        aid = ref["annotation_id"]
        target = targets[aid]
        rows = grouped.get(aid, [])
        result = {"annotation_id": aid, "outcome": "missing" if not rows else "invalid",
                  "value_hit": None, "status_hit": None, "label_hit": None,
                  "material_hit": None, "page_hit": None, "bbox_iou": None, "bbox_hit": None}
        if len(rows) == 1 and not annotation_errors(rows[0], target, tasks[target["audit_unit_id"]]):
            prediction = rows[0]
            overlap = iou(prediction["bbox"], ref["expected_bbox"])
            result.update(outcome="completed", value=prediction["value"], status=prediction["status"],
                          value_hit=annotation_values_equal(prediction["value"], ref["expected_value"]),
                          status_hit=prediction["status"] == ref["expected_status"],
                          label_hit=prediction["label"] == ref["expected_label"],
                          label=prediction["label"], material_id=prediction["material_id"],
                          page_index=prediction["page_index"], bbox=prediction["bbox"],
                          material_hit=prediction["material_id"] == ref["material_id"],
                          page_hit=prediction["page_index"] == ref["page_index"],
                          bbox_iou=overlap, bbox_hit=overlap >= ref["bbox_iou_min"])
        detail.append(result)
    return detail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=Path)
    parser.add_argument("--artifacts", type=Path, help="Build directory for outputs stored outside the build's parent")
    parser.add_argument("--input", type=Path, default=ROOT.parent / "demo" / "inputs" / "tasks.jsonl")
    parser.add_argument("--references", type=Path, help="Independent audit reference JSONL for a local fixture")
    parser.add_argument("--annotation-input", type=Path, default=ANNOTATIONS / "inputs" / "tasks.jsonl")
    parser.add_argument("--targets", type=Path, default=ANNOTATIONS / "inputs" / "targets.jsonl")
    parser.add_argument("--skip-annotations", action="store_true", help="Skip annotation scoring for an audit-only batch")
    parser.add_argument("--evidence-reviews", type=Path, help="JSONL of source-image reviews bound to prediction trace IDs")
    args = parser.parse_args()
    tasks = index_inputs(read_rows(args.input, False))
    references = [row for row in read_rows(args.references or DEV / "references" / "audit_gold.jsonl", False)
                  if row["audit_unit_id"] in tasks]
    if {row["audit_unit_id"] for row in references} != set(tasks):
        raise ValueError("Every scheduled task must have exactly one public reference")
    predictions = read_rows(args.run / "predictions.jsonl")
    manifest = json.loads(((args.artifacts or args.run / "build") / "artifact_manifest.json").read_text(encoding="utf-8"))
    versions = {f"{entry['rule_id']}@{entry['rule_version']}": entry["artifact_version"]
                for entry in manifest["entries"]}
    matrix_ids = set()
    if not args.references:
        matrix_ids = {item["audit_unit_id"] for item in json.loads(
            (DEV / "矩阵教学索引.json").read_text(encoding="utf-8"))}
    groups = {}
    def score_group(group):
        ids = {row["audit_unit_id"] for row in group}
        subset = [row for row in predictions if isinstance(row, dict) and row.get("audit_unit_id") in ids]
        return metric(group, subset, tasks, versions)

    for key in sorted({f"{row['rule_id']}@{row['rule_version']}" for row in references}):
        group = [row for row in references if f"{row['rule_id']}@{row['rule_version']}" == key]
        groups[key] = score_group(group)
    if matrix_refs := [row for row in references if row["audit_unit_id"] in matrix_ids]:
        groups["R050_matrix"] = score_group(matrix_refs)
    total = metric(references, predictions, tasks, versions)
    count = Counter(row.get("audit_unit_id") for row in predictions if isinstance(row, dict))
    rows_by_id = {row.get("audit_unit_id"): row for row in predictions if isinstance(row, dict)}
    evidence = {"completed_valid_outputs": 0, "outputs_with_evidence": 0, "page_references": 0,
                "boxed_references": 0, "image_content_auto_verified": False}
    for uid, task in tasks.items():
        row = rows_by_id.get(uid)
        version = versions.get(f"{task['rule_id']}@{task['rule_version']}")
        if (count[uid] != 1 or version is None or prediction_errors(row, task, version)
                or row["execution_status"] != "completed"):
            continue
        evidence["completed_valid_outputs"] += 1
        evidence["outputs_with_evidence"] += bool(row["evidence"])
        evidence["page_references"] += len(row["evidence"])
        evidence["boxed_references"] += sum("bbox" in item for item in row["evidence"])
    errors = []
    for ref in references:
        uid = ref["audit_unit_id"]
        if uid in total["correct_ids"]:
            continue
        row = rows_by_id.get(uid, {})
        errors.append({"audit_unit_id": uid, "rule_id": ref["rule_id"], "rule_version": ref["rule_version"],
                       "expected_label": ref["label"], "expected_applicability": ref["applicability"],
                       "outcome": total["outcomes"][uid], "predicted_applicability": row.get("applicability"),
                       "error_code": row.get("error_code"), "reason": row.get("reason")})
    reviews = read_rows(args.evidence_reviews, False) if args.evidence_reviews else []
    decisive = decisive_evidence_checks(references, rows_by_id, total["outcomes"], reviews)
    report = {"protocol_version": "1.3.1", "scope": "local_fixture" if args.references else "public_development", "groups": groups,
              "total": total, "evidence": evidence, "incorrect_units": errors,
              "decisive_evidence": decisive}
    if not args.skip_annotations:
        ann_tasks = index_inputs(read_rows(args.annotation_input, False))
        ann_targets = read_rows(args.targets, False)
        ann_gold = read_rows(ANNOTATIONS / "references" / "annotation_gold.jsonl", False)
        ann_preds = read_rows(args.run / "annotations.jsonl")
        score, details = score_annotations(ann_gold, ann_preds, ann_tasks)
        report["annotations"] = {"score7": score, "official_details": details,
                                 "checks": annotation_checks(ann_gold, ann_targets, ann_preds, ann_tasks)}
    path = args.run / "evaluation.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, result in list(groups.items()) + [("total", total)]:
        print(f"{name}: {result['correct']}/{result['all']} A={result['accuracy']} "
              f"U={result['correct_decisive_coverage']} Q={result['quality']} "
              f"error={result['error']} invalid={result['invalid']} missing={result['missing']}")
    print(f"Decisive evidence on label-correct outputs: reviewed {decisive['reviewed']}/{decisive['label_correct']}, "
          f"incorrect {len(decisive['label_correct_decisive_evidence_incorrect'])}, pending {len(decisive['pending_ids'])}.")
    if not args.skip_annotations:
        print(f"Annotation: {score}/7.")
    print(f"Report: {path}")


if __name__ == "__main__":
    main()
