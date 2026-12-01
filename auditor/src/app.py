"""Local entry points for audit protocol 1.3.1."""
import argparse
import json
import re
import shutil
import sys
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

import decisions
import advanced
import annotation_facts
from construction import b001_documents
from numeric_rules import FAMILY, compile_parameters
from protocol.artifact_hash import digest_obj, path_digest
from protocol.contracts import annotation_errors, input_errors, prediction_errors, read_rows
from vision import AuditError, Vision, read_json, write_json, write_rows


ROOT = Path(__file__).resolve().parent
VERSIONS = {"B001@3.0", "B001@3.1", "R050@3.0"}
SUPPORTED = VERSIONS | {f"R{i:03}@3.0" for i in range(1, 61)}
DECISION_ORDER = ["applicability", "rule_conflict", "confirmed_violation", "decisive_unknown", "pass"]
COMMON_RUNTIME = (
    "app.py", "vision.py", "transport.py", "decisions.py", "response_diagnostics.py", "protocol/contracts.py",
    "protocol/artifact_hash.py", "server.py", "web/index.html", "web/app.js", "web/style.css",
)
ADVANCED_RUNTIME = ("advanced.py", "annotation_facts.py")
GENERAL_FILES = ("data/规则总则.md", "data/规则口径补充说明.md")

def scoped_dependencies(rule_id):
    # These are the modules and independent prompt fragments on the rule's execution path.
    files = set(COMMON_RUNTIME)
    if rule_id == "B001":
        files.add("construction.py")
    if rule_id == "R050":
        files.update(("matrix_geometry.py","review_identifier_boxes.py"))
    if rule_id not in {"B001", "R050"}:
        files.update(ADVANCED_RUNTIME)
    if rule_id == "R021":
        files.add("label_coordinates.py")
    if rule_id in ("R021", "R060"):
        files.add("field_validation.py")
    if rule_id in advanced.CHECKS:
        files.add("advanced_facts.py")
    if rule_id in advanced.IDENTITY_CHECKS:
        files.update(("identity_rules.py","unreadable_regions.py"))
    if rule_id in FAMILY:
        files.add("numeric_rules.py")
    if rule_id in advanced.CERTIFICATE_RULES:
        files.add("certificate_rules.py")
    if rule_id in {"R005", "R010", "R014", "R042", "R048", "R060"}:
        files.add("review_identifier_boxes.py")
    if rule_id == "R042":
        files.add("rule_prompts/R042.txt")
    return files


def runtime_hashes(rules):
    dependencies = set().union(*(scoped_dependencies(rule["rule_id"]) for rule in rules.values()))
    return {name: path_digest(ROOT / name) for name in sorted(dependencies)}


def selected_prompts(rules):
    prompts=read_json(ROOT/"prompts.json")
    page_reviewers={rule["rule_id"] for rule in rules.values()} & {"B001","R050"}
    return {name:prompts[name] for name in sorted(page_reviewers | {"common"})} if page_reviewers else {}


def rule_build_dependencies(key, rule):
    rules={key:rule}
    return runtime_hashes(rules) | {name:path_digest(ROOT/name) for name in GENERAL_FILES} | {
        f"prompts.json#{name}":digest_obj(text) for name,text in selected_prompts(rules).items()
    }


def build_config(path):
    defaults = read_json(ROOT / "config.json")
    supplied = read_json(path)
    if not isinstance(supplied, dict) or supplied.keys() - defaults.keys():
        raise ValueError("Unknown configuration fields")
    config = defaults | supplied
    model = config["model"]
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise ValueError("model must be a nonempty model ID or null")
    if (type(config["timeout_seconds"]) not in (int, float) or not 0 < config["timeout_seconds"] <= 900
            or type(config["max_tokens"]) is not int or not 0 < config["max_tokens"] <= 100000
            or config["token_limit_field"] not in ("max_tokens", "max_completion_tokens")
            or config["image_detail"] not in ("auto", "low", "high")
            or any(type(config[k]) is not bool for k in ("cache", "response_format_json"))):
        raise ValueError("Invalid visual extraction configuration")
    options = config["request_options"]
    allowed = {"temperature", "top_p", "enable_thinking", "thinking", "reasoning_effort"}
    if not isinstance(options, dict) or options.keys() - allowed:
        raise ValueError("Unsupported provider request options")
    return config


def compile_rule(rule):
    policy = dict(rule, decision_order=DECISION_ORDER)
    if rule["rule_id"] == "R050":
        return policy | {
            "applicability": {}, "material_roles": ["certificate_pages"],
            "clauses": {"pairs": rule["rule_text"]},
            "pair_comparison": "component_id:nfkc_strip; model:nfkc_strip_latin_lower_no_space_or_hyphen",
        }
    if rule["rule_id"] != "B001":
        if not rule["rule_text"].strip():
            raise ValueError("Empty rule text")
        if rule["rule_id"] in FAMILY:
            policy["numeric_policy"] = compile_parameters(rule)
        if rule["rule_id"] == "R042":
            policy["extraction_instruction"] = (ROOT/"rule_prompts/R042.txt").read_text(encoding="utf-8").strip()
        return policy | {"review_mode": "multi_page"}
    numbered = dict(re.findall(r"(?m)^([1-6])\. (.+)$", rule["rule_text"]))
    limit = re.search(r"不小于 (\d+) 毫米", numbered["2"])
    if not limit:
        raise ValueError("B001 rule text has no recognizable threshold")
    return policy | {
        "applicability": {"market": "Q", "category": "桌面灯", "power_mode": "可充电"},
        "small_package_mm": int(limit[1]), "material_roles": ["package_photos", "tag_photos", "certificate_pages"],
        "clauses": {name: numbered[str(index)] for index, name in enumerate(
            ("label", "carrier", "certificate", "date", "conflict", "priority"), start=1)},
        "number_format": "QLAB-[0-9]{6}", "date_interval": "closed",
    }


def build(args):
    rules = {}
    for rule in read_rows(args.rules, missing_ok=False):
        key = f"{rule['rule_id']}@{rule['version']}"
        if key in rules:
            raise ValueError(f"Duplicate input rule {key}")
        if key not in SUPPORTED:
            raise ValueError(f"Unsupported rule {key}")
        rules[key] = compile_rule(rule)
    if not rules:
        raise ValueError("No rules to build")
    config = build_config(args.config)
    prompts = selected_prompts(rules)
    out = args.out
    if out.exists() and (not out.is_dir() or out.is_symlink() or any(out.iterdir())):
        raise ValueError("Build output must be a new or empty directory")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".build-") as temporary:
        staging = Path(temporary) / "build"
        engine = staging / "engine"
        engine.mkdir(parents=True)
        shutil.copyfile(ROOT / "decisions.py", engine / "decisions.py")
        dependencies = runtime_hashes(rules)
        construction_dependencies = {key:rule_build_dependencies(key, rule)
                                     for key,rule in rules.items() if rule["rule_id"]=="B001"}
        write_json(engine / "sop-build-policy.json", b001_documents(rules, construction_dependencies))
        write_json(engine / "policy.json", {
            "protocol_version": "1.3.1", "rules": dict(sorted(rules.items())), "decision_order": DECISION_ORDER,
            "inputs": {"rule_source_sha256": path_digest(args.rules), "config_sha256": digest_obj(config)},
            "runtime_sha256": dependencies, "vision": config, "prompts": prompts,
            "general": (ROOT / "data/规则总则.md").read_text(encoding="utf-8"),
            "supplement": (ROOT / "data/规则口径补充说明.md").read_text(encoding="utf-8"),
            "tool": {"transport": "openai_chat_completions", "bbox_format": "normalized_xyxy",
                     "source_frame": "original_page", "gateway_env": "OPENAI_BASE_URL", "gateway_required": True,
                     "key_env": "OPENAI_API_KEY"},
        })
        digest = path_digest(engine)
        write_json(staging / "artifact_manifest.json", {"entries": [
            {"rule_id": r["rule_id"], "rule_version": r["version"], "artifact_version": "sha256:" + digest,
             "path": "engine", "sha256": digest} for _, r in sorted(rules.items())
        ]})
        if out.exists():
            out.rmdir()
        staging.rename(out)
    print(f"Built {len(rules)} rule versions. Artifact SHA256: {path_digest(out)}")


class Auditor:
    def __init__(self, artifacts, cache_dir):
        manifest = read_json(artifacts / "artifact_manifest.json")
        engine = artifacts / "engine"
        digest = path_digest(engine)
        self.version = "sha256:" + digest
        entries = manifest["entries"]
        keys = {f"{entry['rule_id']}@{entry['rule_version']}" for entry in entries}
        if (len(entries) != len(keys) or not keys or not keys <= SUPPORTED or
                any(entry["path"] != "engine" or entry["sha256"] != digest or
                    entry["artifact_version"] != self.version for entry in entries)):
            raise ValueError("Artifact manifest does not match its frozen engine")
        self.policy = read_json(engine / "policy.json")
        if (self.policy["protocol_version"] != "1.3.1" or set(self.policy["rules"]) != keys
                or self.policy["runtime_sha256"] != runtime_hashes(self.policy["rules"])
                or path_digest(engine / "decisions.py") != path_digest(ROOT / "decisions.py")):
            raise ValueError("Frozen artifact requires the runtime version used to build it")
        self.decisions = decisions
        self.vision = Vision(self.policy["vision"], self.policy["prompts"], cache_dir)

    def audit(self, task, input_root, include_annotations=False):
        started = time.monotonic()
        trace = {k: task[k] for k in ("audit_unit_id", "rule_id", "rule_version")}
        trace.update(trace_id=uuid.uuid4().hex, artifact_version=self.version,
                     model=self.policy["vision"]["model"], calls=[], observations=[])
        prediction = {k: trace[k] for k in ("audit_unit_id", "rule_id", "rule_version", "trace_id", "artifact_version")}
        prediction["cost_units"] = None
        key = f"{task['rule_id']}@{task['rule_version']}"
        rule = self.policy["rules"].get(key)
        pages = []
        findings = []
        applies = None
        try:
            if rule is None:
                raise AuditError("rule_artifact_missing", "未构建任务所指定的规则版本。")
            if "small_package_mm" in rule:
                trace["rule_parameters"]={"declaration_field":"package_longest_edge_mm",
                    "threshold_mm":rule["small_package_mm"]}
            if rule.get("review_mode") == "multi_page":
                result = advanced.review(task, input_root, rule, self.policy, self.vision, trace)
                if include_annotations and result["applicability"]=="applicable":
                    pages = annotation_facts.source_pages(task, trace)
            else:
                applies, _, _ = self.decisions.applicability(task, rule)
                if applies == "applicable":
                    for material in self.decisions.expected_materials(task, rule):
                        facts = self.vision.extract(input_root, material, task["rule_id"], task["rule_version"], trace["calls"])
                        pages.append((material, facts))
                        trace["observations"].append({"material_id": material["material_id"],
                                                      "page_index": material["page_index"], "facts": facts})
                result = self.decisions.decide(task, pages, rule)
            findings = result.pop("findings")
            # Preserve protocol headroom for reasons and the identifiers on long documents.
            total = 0
            bounded = []
            for item in result["evidence"]:
                total += len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
                if total > 380000:
                    trace["evidence_truncated"] = True
                    break
                bounded.append(item)
            result["evidence"] = bounded
            prediction.update(result, execution_status="completed", latency_ms=0)
            issues = prediction_errors(prediction, task, self.version)
            if issues:
                raise AuditError("invalid_prediction", "审核输出校验失败 " + ", ".join(issues))
        except AuditError as exc:
            prediction.update(execution_status="error", label=None, applicability=applies, reason_code="execution_error",
                              reason=str(exc), error_code=exc.code, evidence=[])
            findings = []
        except Exception as exc:
            prediction.update(execution_status="error", label=None, applicability=applies, reason_code="execution_error",
                              reason="审核程序异常 " + type(exc).__name__, error_code="internal_error", evidence=[])
            findings = []
        prediction["latency_ms"] = round((time.monotonic() - started) * 1000, 2)
        trace.update(execution_status=prediction["execution_status"], latency_ms=prediction["latency_ms"],
                     call_count=sum(event["call_count"] for event in trace["calls"]), findings=findings)
        if prediction["execution_status"] == "error":
            trace["error_code"] = prediction["error_code"]
        # In-run observations can exceed the prediction JSONL limit for large matrices.
        return prediction, trace, pages, rule


def load_tasks(path):
    tasks = {}
    for task in read_rows(path, missing_ok=False):
        issues = input_errors(task)
        if issues:
            raise ValueError(f"Invalid input task: {issues}")
        uid = task["audit_unit_id"]
        if uid in tasks:
            raise ValueError(f"Duplicate input task: {uid}")
        tasks[uid] = task
    return tasks


def sidecar(path, suffix):
    return path.with_name(path.name + suffix)


def infer(args):
    auditor = Auditor(args.artifacts, args.out.parent / "vision-cache")
    tasks = load_tasks(args.input)
    predictions, traces = [], []
    for task in tasks.values():
        prediction, trace, _, _ = auditor.audit(task, args.input.parent)
        predictions.append(prediction)
        traces.append(trace)
    write_rows(args.out, predictions)
    write_rows(sidecar(args.out, ".trace.jsonl"), traces)
    print(f"Wrote {len(predictions)} predictions, {sum(r['execution_status']=='error' for r in predictions)} errors.")


def mentioned(text, token):
    return token and re.search(r"(?<![A-Za-z0-9_-])" + re.escape(token) + r"(?![A-Za-z0-9_-])", text)


def extract_annotation(target, pages, decisions):
    instruction = decisions.clean(target["target"])
    selected = []
    for material, page in pages:
        if (material["material_id"], material["page_index"]) != (target["material_id"], target["page_index"]):
            continue
        selected.extend(annotation_facts.region_answers(instruction,page.get("annotation_regions",[]),decisions.clean))
        for obj in page.get("objects", []):
            if "未作废" in instruction and obj["validity"] != "active":
                continue
            if "未作废" not in instruction and "作废" in instruction and obj["validity"] != "void":
                continue
            fields = sorted(obj["fields"], key=lambda field: -len(decisions.NAMES[field]))
            for name in fields:
                if decisions.NAMES[name] not in instruction:
                    continue
                field = obj["fields"][name]
                if field["status"] == "missing" or field["bbox"] is None:
                    break
                if field["status"] == "unreadable":
                    selected.append((None, "unreadable", field["bbox"]))
                    break
                omit_name = any(token in instruction for token in ("不包含字段名","不含字段名","只提取字段值"))
                full = not omit_name and any(token in instruction for token in ("完整", "包含字段名", "整行"))
                value = field["line"] if full else field["value"]
                if not value:
                    break
                status = "value"
                if name == "number" and not decisions.SERIAL.fullmatch(decisions.clean(field["value"])):
                    status = "invalid_value"
                if name in ("start", "end") and decisions.calendar(field["value"]) is None:
                    status = "invalid_value"
                selected.append((decisions.clean(value), status, field["bbox"]))
                break
        for table in page.get("tables", []):
            if table["kind"] != "matrix":
                continue
            for component, printed, status, bbox in decisions.table_pairs(table):
                if bbox is None or not mentioned(instruction, decisions.clean(component)) or not mentioned(instruction, decisions.clean(printed)):
                    continue
                value = table["legend"].get(status)
                selected.append((decisions.clean(value) if value else None,
                                 "unreadable" if status == "unreadable" else "value", bbox))
    if len(selected) != 1:
        raise AuditError("annotation_target_unresolved", "无法从事实唯一定位要求的文本行、遮挡区或格子。")
    value, status, bbox = selected[0]
    return {"value": value, "status": status, "bbox": bbox}


def annotate(args):
    auditor = Auditor(args.artifacts, args.out.parent / "vision-cache")
    tasks = load_tasks(args.input)
    targets = read_rows(args.targets, missing_ok=False)
    results, failures, traces = [], [], {}
    seen = set()
    for target in targets:
        aid, uid = (target[k] for k in ("annotation_id", "audit_unit_id"))
        if aid in seen or uid not in tasks:
            raise ValueError("Duplicate annotation target or unknown task")
        seen.add(aid)
        if uid not in traces:
            traces[uid] = auditor.audit(tasks[uid], args.input.parent, include_annotations=True)
        pred, trace, pages, _ = traces[uid]
        try:
            if pred["execution_status"] == "error":
                raise AuditError(pred["error_code"], pred["reason"])
            entry = {k: target[k] for k in ("annotation_id", "audit_unit_id", "material_id", "page_index")}
            entry.update(extract_annotation(target, pages, auditor.decisions), label=pred["label"])
            issues = annotation_errors(entry, target, tasks[uid])
            if issues:
                raise AuditError("invalid_annotation", "标注校验失败 " + ", ".join(issues))
            results.append(entry)
        except AuditError as exc:
            failures.append({"annotation_id": aid, "audit_unit_id": uid, "trace_id": trace["trace_id"],
                             "error_code": exc.code, "reason": str(exc)})
    write_rows(args.out, results)
    write_json(sidecar(args.out, ".errors.json"), failures)
    write_rows(sidecar(args.out, ".trace.jsonl"), [x[1] for x in traces.values()])
    print(f"Wrote {len(results)} annotations, {len(failures)} errors.")


def serve(args):
    from server import serve_local
    serve_local(args.run, args.input, args.port, recorded=args.recorded, artifacts=args.artifacts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, parameters in {
        "build": ("rules", "config", "out"),
        "infer": ("input", "artifacts", "out"),
        "annotate": ("input", "targets", "artifacts", "out"),
    }.items():
        command = commands.add_parser(name)
        for parameter in parameters:
            command.add_argument("--" + parameter, required=True, type=Path)
    web = commands.add_parser("serve")
    web.add_argument("--run", required=True, type=Path)
    web.add_argument("--input", type=Path, default=ROOT / "data" / "inputs" / "tasks.jsonl")
    web.add_argument("--port", type=int, default=8000)
    web.add_argument("--artifacts", type=Path)
    web.add_argument("--recorded", action="store_true", help="Display persisted outputs without model calls")
    args = parser.parse_args()
    try:
        globals()[args.command](args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
