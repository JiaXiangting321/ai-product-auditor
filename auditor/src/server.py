"""Loopback web front end over the same Auditor used by infer and annotate."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from advanced_facts import anchor_caption
from app import Auditor, ROOT, load_tasks
from decisions import clean
from protocol.contracts import prediction_errors, read_rows
from vision import AuditError, material_image, read_json


ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


def audit_result(prediction, trace, call_count, task):
    result = {"prediction": prediction, "findings": trace["findings"], "call_count": call_count}
    if prediction["execution_status"] != "completed":
        return result
    if calculation := trace.get("weight_check", {}).get("calculation"):
        result["weight_calculation"] = calculation

    if task["rule_id"]=="R048":
        names = {"issued":"签发日","start":"有效起始日","end":"有效截止日"}
        result["date_sources"] = {
            "document":[{"material_id":page["material_id"],"page_index":page["page_index"],
                         "field":names[name],"value":field.get("value"),"status":field["status"]}
                        for page in trace.get("certificate_check",{}).get("facts",[])
                        for name,field in page["fields"].items()],
            "task":{"撤回日":task.get("metadata",{}).get("withdrawal_date"),"审核基准日":task.get("review_date")},
        }

    review = trace.get("structured_review", {})
    if review.get("schema") != "occlusion_pages":
        return result
    # Bind the display to the final exported citations, including any source-based box expansion.
    citations = {(e["material_id"], e["page_index"], e["fact"]): e for e in prediction["evidence"]}
    views = {"occluded": [], "readable": []}
    for page in review["facts"]:
        state = page["target"]["status"]
        if state not in views:
            continue
        for anchor in page["anchors"]:
            if clean(anchor["name"]) != "材料编号":
                continue
            value = anchor["value"].strip() if anchor["status"] == "readable" else None
            key = page["material_id"], page["page_index"], anchor_caption("材料编号", value)
            if proof := citations.get(key):
                views[state].append({"value": value, "proof": proof})
    if len(views["occluded"]) == len(views["readable"]) == 1:
        result["number_comparison"] = [views["occluded"][0], views["readable"][0]]
    return result


def recorded_results(run, tasks, version):
    traces = {}
    for trace in read_rows(run / "predictions.jsonl.trace.jsonl", missing_ok=False):
        if trace["trace_id"] in traces:
            raise ValueError("Duplicate recorded trace ID")
        traces[trace["trace_id"]] = trace
    results = {}
    for prediction in read_rows(run / "predictions.jsonl", missing_ok=False):
        uid = prediction["audit_unit_id"]
        trace = traces.get(prediction["trace_id"])
        if (uid not in tasks or uid in results or not trace or trace["audit_unit_id"] != uid
                or trace["artifact_version"] != version or prediction_errors(prediction, tasks[uid], version)):
            raise ValueError("Recorded result does not match task, trace or artifact")
        results[uid] = audit_result(prediction, trace, 0, tasks[uid])
    return results


def serve_local(run, input_path, port, recorded=False, artifacts=None):
    auditor = Auditor(artifacts or run / "build", None if recorded else run / "vision-cache")
    tasks = load_tasks(input_path)
    replay = recorded_results(run, tasks, auditor.version) if recorded else None
    provenance_path = run / "provenance.json"
    cases = {row["audit_unit_id"]: row for row in read_json(provenance_path)["cases"]} if recorded and provenance_path.is_file() else {}
    exports = {name: run / name for name in (
        "predictions.jsonl","annotations.jsonl","conclusion.json","evidence.json","resource-report.json"
    ) if recorded and (run / name).is_file()}
    trace_lock = Lock()
    trace_path = run / "browser.trace.jsonl"

    class Handler(BaseHTTPRequestHandler):
        def send(self, body, media, status=200):
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; object-src 'none'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def as_json(self, body, status=200):
            self.send(json.dumps(body, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8", status)

        def valid_host(self):
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self):
            if not self.valid_host():
                return self.as_json({"message": "仅允许本机访问。"}, 403)
            url = urlsplit(self.path)
            if url.path in ASSETS:
                name, media = ASSETS[url.path]
                return self.send((ROOT / "web" / name).read_bytes(), media + "; charset=utf-8")
            if url.path == "/api/tasks":
                return self.as_json({"tasks": list(tasks.values()), "model": auditor.policy["vision"]["model"],
                                     "mode": "recorded" if recorded else "live",
                                     "cases": cases, "exports": list(exports),
                                     "rules": {key: {name: rule[name] for name in ("title", "rule_text")}
                                               for key, rule in auditor.policy["rules"].items()}})
            if url.path.startswith("/exports/"):
                name = url.path.removeprefix("/exports/")
                if name in exports:
                    media = "application/x-ndjson" if name.endswith(".jsonl") else "application/json"
                    return self.send(exports[name].read_bytes(),media+"; charset=utf-8")
            if url.path == "/api/material":
                query = parse_qs(url.query)
                task = tasks.get(query.get("unit", [""])[0])
                if task:
                    requested_page = query.get("page", [None])[0]
                    for material in task["materials"]:
                        if (material["material_id"] == query.get("material", [""])[0]
                                and requested_page in (None, str(material["page_index"]))):
                            try:
                                body, media = material_image(input_path.parent, material)
                                return self.send(body, media)
                            except AuditError as exc:
                                return self.as_json({"message": str(exc)}, 422)
            return self.as_json({"message": "找不到资源。"}, 404)

        def do_POST(self):
            host = self.headers.get("Host")
            origin = self.headers.get("Origin")
            if not self.valid_host() or (origin and origin != f"http://{host}"):
                return self.as_json({"message": "仅允许本机页面发起审核。"}, 403)
            if self.path != "/api/audit":
                return self.as_json({"message": "找不到审核入口。"}, 404)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                request = json.loads(self.rfile.read(size))
                task = tasks[request["audit_unit_id"]]
            except (ValueError, TypeError, KeyError):
                return self.as_json({"message": "审核任务请求无效。"}, 400)
            if replay is not None:
                result = replay.get(task["audit_unit_id"])
                if result is None:
                    return self.as_json({"message": "没有该任务的已保存审核记录。"}, 404)
                return self.as_json(result)
            prediction, trace, _, _ = auditor.audit(task, input_path.parent)
            trace["source"] = "browser"
            with trace_lock, trace_path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(trace, ensure_ascii=False, allow_nan=False) + "\n")
            return self.as_json(audit_result(prediction, trace, trace["call_count"], task))

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Local audit: http://127.0.0.1:{port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
