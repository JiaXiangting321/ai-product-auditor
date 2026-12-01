"""Run a sealed 36-task batch with a per-request spend check and durable attempt ledger."""

import argparse
from collections import Counter, defaultdict
import fcntl
from io import BytesIO
import json
import os
from pathlib import Path
import re
import uuid
from urllib.error import HTTPError
from urllib.request import Request

from advanced import request_content
from app import Auditor, load_tasks
from protocol.artifact_hash import digest_bytes, path_digest
from transport import StagedOpener
from vision import read_json, response_usage, write_json, write_rows


BASE_URL = "http://127.0.0.1:1/v1"
MODEL = "gpt-6-luna"
OUTPUT_LIMIT = 2048
CAP_NANODOLLARS = 100_000_000
MAX_RESPONSE = 4 * 1024 * 1024 + 1


def cost(prompt_tokens, completion_tokens):
    return 100 * prompt_tokens + 500 * completion_tokens


def dollars(nanodollars):
    return round(nanodollars / 1_000_000_000, 9)


def input_allowance(content):
    text = "\n".join(item["text"] for item in content if item["type"] == "text")
    return len(text.encode()) + 128 + 3000 * sum(item["type"] == "image_url" for item in content)


def persist(path, value):
    """Flush the attempt journal before a request, even when its directory was new."""
    write_json(path, value)
    with path.open("rb") as file:
        os.fsync(file.fileno())
    for directory in (path.parent, path.parent.parent):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class RecordedOpener(StagedOpener):
    def __init__(self, response_path, request_path, expected_content, use_proxy=False):
        super().__init__(use_proxy=use_proxy)
        self.response_path = response_path
        self.request_path = request_path
        self.expected_content = expected_content
        self.sent = 0

    def open(self, request, timeout, *, event=None):
        body = json.loads(request.data)
        if (self.sent or self.request_path.exists() or request.get_method() != "POST"
                or request.full_url != BASE_URL + "/chat/completions"
                or body != {"model": MODEL, "reasoning_effort": "none",
                            "max_completion_tokens": OUTPUT_LIMIT,
                            "messages": [{"role": "user", "content": self.expected_content}]}):
            raise ValueError("Outgoing request did not match the sealed payload and limits")
        persist(self.request_path, {
            "url": request.full_url, "method": request.get_method(), "model": body["model"],
            "max_completion_tokens": body["max_completion_tokens"], "reasoning_effort": body["reasoning_effort"],
            "images": sum(item["type"] == "image_url" for item in self.expected_content),
            "request_body_sha256": digest_bytes(request.data),
        })
        self.sent = 1
        try:
            with super().open(request, timeout=timeout, event=event) as response:
                raw = response.read(MAX_RESPONSE)
                self.store(response.status, response.headers.get("x-request-id"), raw)
                buffered = BytesIO(raw)
                buffered.status = response.status
                return buffered
        except HTTPError as exc:
            self.store(exc.code, exc.headers.get("x-request-id"), exc.read(MAX_RESPONSE))
            exc.file.seek(0)
            raise

    def store(self, status, request_id, raw):
        text = raw.decode("utf-8", errors="replace").replace(os.environ["OPENAI_API_KEY"], "[redacted]")
        text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[redacted]", text)
        persist(self.response_path, {"status": status, "request_id": request_id, "body": text})


def summarize(folder, tasks, stop):
    results = {}
    sent = 0
    totals = defaultdict(Counter)
    for uid, task in tasks.items():
        attempt = folder / "attempts" / f"{uid}.json"
        if not attempt.exists():
            continue
        data = read_json(attempt)
        invoked = (folder / "requests" / f"{uid}.json").exists()
        sent += invoked
        group = totals[f"{task['rule_id']}@{task['rule_version']}"]
        group["attempted_tasks"] += 1
        group["calls"] += invoked
        if data["status"] == "final":
            results[uid] = data
        usage = data.get("usage")
        if usage is not None:
            group.update(input_tokens=usage["prompt_tokens"], output_tokens=usage["completion_tokens"],
                         cost_nanos=cost(usage["prompt_tokens"], usage["completion_tokens"]))
        elif invoked:
            group.update(usage_unknown_calls=1, reserved_nanos=data["reserved_nanos"])
    grand = sum(totals.values(), Counter())
    def fields(key, value):
        return {"group": key, "attempted_tasks": value["attempted_tasks"], "calls": value["calls"],
                "input_tokens": value["input_tokens"], "output_tokens": value["output_tokens"],
                "usage_unknown_calls": value["usage_unknown_calls"], "estimated_usd": dollars(value["cost_nanos"]),
                "unknown_usage_reserve_usd": dollars(value["reserved_nanos"])}
    write_rows(folder / "predictions.jsonl", [item["prediction"] for item in results.values()])
    write_rows(folder / "predictions.jsonl.trace.jsonl", [item["trace"] for item in results.values()])
    write_json(folder / "resource-report.json", {
        "state": stop, "planned_tasks": len(tasks), "recorded_results": len(results), "calls": sent,
        "cap_usd": dollars(CAP_NANODOLLARS), "spend_type": "usage_estimate_not_invoice",
        "groups": [fields(key, value) for key, value in sorted(totals.items())],
        "total": fields("all", grand), "unexecuted_or_unrecorded_ids": [uid for uid in tasks if uid not in results],
    })
    return grand["cost_nanos"] + grand["reserved_nanos"]


def verify_connection(folder):
    raise RuntimeError("Historical attempt journal fixture has no live connectivity entry.")


def recover_interrupted_attempts(folder, tasks, version):
    """Close started attempts without resending them. The original reservation survives."""
    closed = set()
    for uid, task in tasks.items():
        path = folder / "attempts" / f"{uid}.json"
        if not path.exists():
            continue
        data = read_json(path)
        if data["status"] == "final":
            if data["prediction"].get("error_code") == "interrupted_attempt":
                closed.add(uid)
            continue
        if data["status"] != "started":
            raise ValueError(f"Unknown attempt state for {uid}")
        invoked = (folder / "requests" / f"{uid}.json").exists()
        response_path = folder / "responses" / f"{uid}.json"
        wire = read_json(response_path) if response_path.exists() else {}
        usage = None
        if wire:
            try:
                usage = response_usage(json.loads(wire["body"]))
            except (ValueError, TypeError, AttributeError):
                pass
        if not isinstance(usage, dict) or not all(type(usage.get(field)) is int
                                                 for field in ("prompt_tokens", "completion_tokens")):
            usage = None
        header = {key: task[key] for key in ("audit_unit_id", "rule_id", "rule_version")}
        header.update(trace_id=uuid.uuid4().hex, artifact_version=version)
        event = dict(status="error", call_count=int(invoked or bool(wire)), error_code="interrupted_attempt",
                     usage=usage, http_status=wire.get("status"), request_id=wire.get("request_id"),
                     transport={"route": "unknown", "failure_stage": "unknown", "stages": {}})
        prediction = dict(header, execution_status="error", label=None, applicability=None, evidence=[],
                          latency_ms=0, cost_units=None, reason_code="execution_error", error_code="interrupted_attempt",
                          reason="运行中断，已登记的任务保留为执行错误。")
        trace = dict(header, execution_status="error", error_code="interrupted_attempt", calls=[event],
                     findings=[], observations=[], call_count=event["call_count"])
        persist(path, data | {"status": "final", "prediction": prediction, "trace": trace, "usage": usage})
        closed.add(uid)
    return closed


def execute(folder, recover_connection=False, resume_interrupted=False, use_proxy=False):
    seal = read_json(folder / "manifest.json")
    if any(path_digest(folder / path) != digest for path, digest in seal["files"].items()):
        raise ValueError("Frozen source, build, tasks, or assets changed")
    tasks = load_tasks(folder / "tasks.jsonl")
    if (list(tasks) != seal["task_ids"] or len(tasks) != 36
            or seal["cap_usd"] != dollars(CAP_NANODOLLARS)):
        raise ValueError("Frozen task IDs or spending limit changed")
    if not os.environ.get("OPENAI_API_KEY"):
        raise ValueError("OPENAI_API_KEY is missing from this process")
    os.environ["OPENAI_BASE_URL"] = BASE_URL
    auditor = Auditor(folder / "build", None)
    config = auditor.vision.config
    if (config["model"], config["token_limit_field"], config["max_tokens"]) != (
            MODEL, "max_completion_tokens", OUTPUT_LIMIT):
        raise ValueError("Model or output limit differs from approval")
    contents = {}
    for uid, task in tasks.items():
        policy = auditor.policy["rules"][f"{task['rule_id']}@{task['rule_version']}"]
        if policy.get("review_mode") != "multi_page":
            raise ValueError("Unapproved execution mode")
        contents[uid] = request_content(task, folder, policy, auditor.policy)
    with (folder / "execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        first_uid = next(iter(tasks))
        first_file = folder / "attempts" / f"{first_uid}.json"
        recovery_fixed = False
        if (folder / "resource-report.json").exists():
            previous = read_json(folder / "resource-report.json")["state"]
            allowed = {"running", "completed"} | ({"uncertain_attempt"} if resume_interrupted else set())
            if previous not in allowed:
                if not recover_connection or previous != "first_case_gate_failed":
                    raise ValueError(f"Run is paused: {previous}")
                first = read_json(first_file)
                if (first["prediction"].get("error_code") != "model_connection_error"
                        or (folder / "responses" / f"{first_uid}.json").exists()
                        or len(list((folder / "attempts").glob("*.json"))) != 1):
                    raise ValueError("Recovery is only for the interrupted initial connection")
                verify_connection(folder)
            recovery_fixed = (folder / "recovery-check.json").exists()
        elif recover_connection:
            raise ValueError("Recovery requires the paused initial attempt")
        interrupted = recover_interrupted_attempts(folder, tasks, auditor.version) if resume_interrupted else set()
        charged = summarize(folder, tasks, "running")
        checkpoint_id = next((uid for uid in list(tasks)[int(recovery_fixed):] if uid not in interrupted), None)
        protocol_failures = Counter()
        for position, (uid, task) in enumerate(tasks.items(), 1):
            attempt = folder / "attempts" / f"{uid}.json"
            if attempt.exists():
                existing = read_json(attempt)
                if existing["status"] != "final":
                    summarize(folder, tasks, "uncertain_attempt")
                    return
                if signature := existing.get("protocol_failure"):
                    protocol_failures[signature] += 1
                gate = existing.get("stop")
                if gate and not (recovery_fixed and position == 1 and gate == "first_case_gate_failed"):
                    summarize(folder, tasks, gate)
                    return
                continue
            reserve = cost(input_allowance(contents[uid]), OUTPUT_LIMIT)
            if charged + reserve > CAP_NANODOLLARS:
                summarize(folder, tasks, "budget_stop")
                return
            info = {"status": "started", "reserved_nanos": reserve}
            persist(attempt, info)
            opener = RecordedOpener(folder / "responses" / f"{uid}.json", folder / "requests" / f"{uid}.json",
                                    contents[uid], use_proxy=use_proxy)
            auditor.vision.opener = opener
            prediction, trace, _, _ = auditor.audit(task, folder)
            event = next(iter(trace["calls"]), {})
            usage = event.get("usage")
            if not isinstance(usage, dict) or not all(type(usage.get(field)) is int
                                                     for field in ("prompt_tokens", "completion_tokens")):
                usage = None
            error = prediction.get("error_code")
            status = event.get("http_status")
            stop = None
            signature = None
            if error in {"invalid_prediction", "invalid_model_response"}:
                signature = f"{error}: {prediction['reason']}"
                protocol_failures[signature] += 1
                if protocol_failures[signature] >= 2:
                    stop = "repeated_protocol_failure"
            if status in {401, 403, 404, 429} or not opener.sent:
                stop = "gateway_or_request_failure"
            first_citations_ok = bool(prediction.get("evidence")) or prediction.get("applicability") == "not_applicable"
            checkpoint = uid == checkpoint_id
            if checkpoint and (status != 200 or error or usage is None or not first_citations_ok):
                stop = "first_case_gate_failed"
            if usage is not None and (usage["completion_tokens"] > OUTPUT_LIMIT
                                      or usage["prompt_tokens"] > input_allowance(contents[uid])):
                stop = "usage_exceeded_planning_allowance"
            persist(attempt, info | {"status": "final", "prediction": prediction, "trace": trace,
                                       "checkpoint": checkpoint,
                                       "usage": usage, "protocol_failure": signature, "stop": stop})
            charged = summarize(folder, tasks, stop or "running")
            print(json.dumps({"position": position, "audit_unit_id": uid, "status": status,
                              "execution_status": prediction["execution_status"], "error": error,
                              "evidence": len(prediction["evidence"]), "usage": usage,
                              "estimated_plus_reserved_usd": dollars(charged), "stop": stop}), flush=True)
            if stop:
                return
        summarize(folder, tasks, "completed")


