"""Persistent Linux CLI for rule import, resumable builds, inspection and export."""
import argparse
from contextlib import redirect_stdout
import csv
import fcntl
import io
import os
import json
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import uuid

import app
from protocol.artifact_hash import digest_obj, path_digest
from protocol.contracts import strict_loads
from vision import atomic_text, read_json, write_json, write_rows


def import_rules(state, source):
    issues = []
    seen = set()
    for line_no, line in enumerate(source.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = strict_loads(line)
            key = row["rule_id"] + "@" + row["version"]
            if key not in app.SUPPORTED or key in seen or not row["title"].strip() or not row["rule_text"].strip():
                raise ValueError("Unsupported, incomplete or duplicate rule")
            app.compile_rule(row)
            if state["rules"].get(key) != row:
                state["latest_build"].pop(key, None)
            state["rules"][key] = row
            seen.add(key)
        except (KeyError, AttributeError, TypeError, ValueError) as exc:
            issues.append(dict(line=line_no, code="invalid_rule", reason=str(exc)))
    receipt = dict(id=uuid.uuid4().hex, imported=len(seen), issues=issues)
    state["imports"].append(receipt)
    return receipt


def build_rules(root, state, selected, config, retry=False):
    options = app.build_config(config)
    built = reused = failed = 0
    for key in selected:
        rule = state["rules"][key]
        dependencies=app.rule_build_dependencies(key,rule)
        task_id = digest_obj({"rule": rule, "config": options, "dependencies": dependencies})
        path = root / "builds" / task_id
        prev = state["jobs"].get(task_id)
        if prev and prev["status"] == "built" and path.is_dir() and path_digest(path) == prev["sha256"]:
            state["latest_build"][key] = task_id
            write_json(root/"state.json", state)
            reused += 1
            continue
        if retry and (not prev or prev["status"] not in {"error","running"}):
            raise ValueError("Retry requires a recorded failure or interrupted task for this rule and configuration")
        job = dict(id=task_id, rule=key, status="running", attempts=(prev or {}).get("attempts", 0)+1,
                   dependencies=dependencies,source_rule_sha256=digest_obj(rule))
        if prev and prev.get("failed_attempts"):
            job["failed_attempts"] = list(prev["failed_attempts"])
        if prev and prev["status"]=="error":
            job.setdefault("failed_attempts",[]).append({k:prev[k] for k in ("attempts","reason","code")})
        state["jobs"][task_id] = job
        write_json(root/"state.json", state)
        started = time.monotonic()
        try:
            if retry and path.exists():
                quarantine = root/"failed-artifacts"/f"{task_id}-attempt-{job['attempts']-1}"
                quarantine.parent.mkdir(exist_ok=True)
                path.rename(quarantine)
                job["recoverable_previous_artifact"] = quarantine.relative_to(root).as_posix()
            if not path.exists():
                with TemporaryDirectory(dir=root) as tmp:
                    source = Path(tmp)/"rule.jsonl"
                    write_rows(source, [rule])
                    with redirect_stdout(sys.stderr):
                        app.build(SimpleNamespace(rules=source, config=config, out=path))
            auditor = app.Auditor(path, None)
            if auditor.policy["rules"] != {key: app.compile_rule(rule)} or auditor.policy["vision"] != options:
                raise ValueError("Unexpected build contents")
            job.update(status="built", sha256=path_digest(path), artifact_version=auditor.version)
            state["latest_build"][key] = task_id
            built += 1
        except (ValueError, KeyError, TypeError, OSError) as exc:
            job.update(status="error", reason=str(exc), code="build_failed")
            failed += 1
        job["seconds"] = round(time.monotonic()-started, 6)
        write_json(root/"state.json", state)
    return dict(built=built, reused=reused, failed=failed)


def export(root, state, path):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["rule_id","rule_version","build_status","artifact_version","artifact_sha256",
                     "trace_path","shared_capabilities","build_seconds","manual_edit_count","accuracy","machine_review_rate",
                     "measurement_notes"])
    for key, rule in sorted(state["rules"].items()):
        if rule["rule_id"] == "B001":
            continue
        job = state["jobs"].get(state["latest_build"].get(key), {})
        if rule["rule_id"] in app.FAMILY:
            capabilities = "structured_observation;source_page_evidence;exact_calendar" if rule["rule_id"] == "R042" else (
                "structured_observation;source_page_evidence;exact_arithmetic")
        elif rule["rule_id"] == "R050":
            capabilities = "component_table"
        elif app.advanced.fact_schema(rule["rule_id"]):
            capabilities = "structured_observation;program_decision;source_page_evidence"
        else:
            capabilities = "multi_page_rule_review"
        writer.writerow([rule["rule_id"],rule["version"],job.get("status","pending"),job.get("artifact_version"),
                         job.get("artifact_version","").removeprefix("sha256:"),
                         os.path.relpath(root/"state.json",path.parent)+"#"+job["id"] if job else "",
                         capabilities,job.get("seconds"),
                         "unknown","N/A","N/A","注册器只掌握现场建设；历史编辑次数及评测需另接独立证据。"])
    atomic_text(path, buffer.getvalue())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("import").add_argument("--rules", type=Path, required=True)
    build = commands.add_parser("build")
    build.add_argument("--rule")
    build.add_argument("--config", type=Path, required=True)
    retry = commands.add_parser("retry")
    retry.add_argument("--rule",required=True)
    retry.add_argument("--config",type=Path,required=True)
    commands.add_parser("status")
    commands.add_parser("errors")
    commands.add_parser("export").add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.root
    root.mkdir(parents=True, exist_ok=True)
    with (root/"registry.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root/"state.json"
        state = read_json(path) if path.exists() else dict(rules={}, jobs={}, imports=[], latest_build={})
        if args.action == "import":
            result = import_rules(state, args.rules)
            write_json(path, state)
        elif args.action in {"build","retry"}:
            keys = [args.rule] if args.rule else sorted(state["rules"])
            result = build_rules(root,state,keys,args.config,retry=args.action=="retry")
        elif args.action == "errors":
            result = {"imports": [r for r in state["imports"] if r["issues"]],
                      "jobs": [j for j in state["jobs"].values() if j["status"]=="error"]}
        elif args.action == "export":
            export(root,state,args.out)
            result = {"path": str(args.out)}
        else:
            result = {"rule_count":len(state["rules"]), "rules":sorted(state["rules"]),
                      "latest_build":state["latest_build"], "jobs":list(state["jobs"].values())}
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
