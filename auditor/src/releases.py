"""Local baseline, candidate and rollback pointers. Only the evaluator handles reference data."""
import argparse
import fcntl
from pathlib import Path
import subprocess
import sys
import time

from app import Auditor
from protocol.artifact_hash import path_digest
from vision import read_json, write_json


def register(path, source=None):
    path = Path(path).resolve()
    record = {"path": str(path), "sha256": path_digest(path)}
    if source is None:
        auditor_version = Auditor(path, None).version
    else:
        source = Path(source).resolve()
        record.update(source=str(source), source_sha256=path_digest(source))
        probe = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                 "from app import Auditor; print(Auditor(Path(sys.argv[2]), None).version)")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(source), str(path)],
                                check=True, text=True, capture_output=True, timeout=20)
        auditor_version = result.stdout.strip()
    if auditor_version != "sha256:" + path_digest(path/"engine"):
        raise ValueError("Runtime did not load the expected engine")
    return record


def current(state):
    record = state["active"]
    if path_digest(record["path"]) != record["sha256"]:
        raise ValueError("Active build contents changed")
    if "source" in record and path_digest(record["source"]) != record["source_sha256"]:
        raise ValueError("Active runtime contents changed")
    return record


def activate(state, candidate, receipt, source=None):
    before = current(state)
    record = register(candidate, source)
    report = read_json(candidate / "iteration_report.json")
    if (before != state["baseline"] or report["base_artifact_sha256"] != before["sha256"]
            or receipt["baseline_sha256"] != before["sha256"] or receipt["candidate_sha256"] != record["sha256"]):
        raise ValueError("Candidate or evaluation receipt parent mismatch")
    if receipt["comparison_inputs_valid"] is not True or receipt["promotion_eligible"] is not True:
        raise ValueError("Candidate did not pass the protection gate")
    state["active"] = record
    state["history"].append(dict(action="activate", before=before, after=record, timestamp=time.time()))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", type=Path, required=True)
    sub = cli.add_subparsers(dest="action", required=True)
    initialize = sub.add_parser("init")
    initialize.add_argument("--baseline", type=Path, required=True)
    initialize.add_argument("--source", type=Path, help="Trusted frozen Python runtime")
    promote = sub.add_parser("activate")
    promote.add_argument("--candidate", type=Path, required=True)
    promote.add_argument("--receipt", type=Path, required=True)
    promote.add_argument("--source", type=Path, help="Trusted frozen Python runtime")
    sub.add_parser("rollback")
    sub.add_parser("current")
    args = cli.parse_args()
    args.state.parent.mkdir(parents=True, exist_ok=True)
    with args.state.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "init":
            if args.state.exists():
                raise ValueError("Release state already exists")
            baseline = register(args.baseline, args.source)
            state = dict(baseline=baseline, active=baseline, history=[])
        else:
            state = read_json(args.state)
            if args.action == "activate":
                activate(state, args.candidate, read_json(args.receipt), args.source)
            elif args.action == "rollback":
                base = state["baseline"]
                if "source" in base and path_digest(base["source"]) != base["source_sha256"]:
                    raise ValueError("Baseline runtime has changed")
                if register(Path(base["path"]), base.get("source")) != base:
                    raise ValueError("Baseline has changed")
                state["history"].append(dict(action="rollback", before=state["active"], after=base, timestamp=time.time()))
                state["active"] = base
        if args.action != "current":
            write_json(args.state, state)
        print(current(state)["path"])


if __name__ == "__main__":
    main()
