"""Independent evaluator for local repair/protection fixtures, using the official gate."""
import argparse
from pathlib import Path

from evaluate_run import read_rows
from quality import gate
from protocol.artifact_hash import path_digest
from vision import read_json, write_json


def assess(base, candidate, repair, protected):
    versions = {}
    for name, path in (("baseline", base), ("candidate", candidate)):
        entries = read_json(path/"artifact_manifest.json")["entries"]
        versions[name] = {}
        for entry in entries:
            actual = path / entry["path"]
            if not actual.resolve().is_relative_to(path.resolve()) or path_digest(actual) != entry["sha256"]:
                raise ValueError("Build manifest hash mismatch")
            versions[name][entry["rule_id"]+"@"+entry["rule_version"]] = entry["artifact_version"]
    outputs = {}
    batches = []
    ids = set()
    for name, folder in (("repair", repair), ("protected", protected)):
        tasks, refs = [read_rows(folder/f, False) for f in ("inputs.jsonl","references.jsonl")]
        task_ids = {t["audit_unit_id"] for t in tasks}
        if task_ids != {r["audit_unit_id"] for r in refs} or task_ids & ids:
            raise ValueError("Repair/protected inputs must be disjoint and fully referenced")
        ids.update(task_ids)
        batches.extend([refs,tasks])
        for stage in versions:
            outputs[stage+"_"+name] = read_rows(folder/(stage+".jsonl"), False)
    result = gate(*batches, outputs, versions)
    return {k:result[k] for k in ("comparison_inputs_valid","promotion_eligible","new_execution_failure_ids","sets")} | {
        "baseline_sha256":path_digest(base), "candidate_sha256":path_digest(candidate),
        "purpose":"local_evaluation", "batch_sizes":{"repair":len(batches[0]),"protected":len(batches[2])}}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline","candidate","repair","protected","out"):
        cli.add_argument("--"+name, required=True, type=Path)
    args = cli.parse_args()
    write_json(args.out, assess(args.baseline,args.candidate,args.repair,args.protected))
