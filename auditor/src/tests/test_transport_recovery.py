"""Local fault injection for both diagnostic routes and the paid-attempt journal."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import select

from app import ROOT, build_config
from evaluate_run import metric, index_inputs
from run_paid_36 import CAP_NANODOLLARS, cost, dollars, execute, persist
from transport import StagedOpener
from vision import AuditError, Vision, read_json, write_json, write_rows


USAGE = {"prompt_tokens": 80, "completion_tokens": 12, "total_tokens": 92}
GATEWAY = {"usage": USAGE, "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}
FAULTS = {
    "disconnect": ("model_connection_error", "wait_response_headers", None, "RemoteDisconnected"),
    "header_timeout": ("model_timeout", "wait_response_headers", None, "TimeoutError"),
    "body_cut": ("model_connection_error", "read_response_body", 200, "IncompleteRead"),
}


@contextmanager
def local_gateway(scenario, contexts=None):
    received = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            if scenario == "disconnect":
                return
            if scenario == "header_timeout":
                time.sleep(.35)
                return
            data = json.dumps(GATEWAY).encode()
            self.send_response(422 if scenario == "http_error" else 200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("x-request-id", "req_local_fixture")
            self.end_headers()
            self.wfile.write(data[:8] if scenario == "body_cut" else data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as gateway:
        port = gateway.server_address[1]
        if contexts:
            gateway.socket = contexts[0].wrap_socket(gateway.socket, server_side=True)
        thread = Thread(target=gateway.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield port, received
        finally:
            gateway.shutdown()
            thread.join()


@contextmanager
def local_tunnel(gateway_port):
    count = []
    class Tunnel(socketserver.StreamRequestHandler):
        def handle(self):
            first = self.rfile.readline().split()
            assert first[0] == b"CONNECT" and first[1] == f"localhost:{gateway_port}".encode()
            for line in self.rfile:
                if line == b"\r\n":
                    break
            else:
                return
            count.append(1)
            with socket.create_connection(("127.0.0.1", gateway_port), timeout=2) as upstream:
                self.connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                endpoints = (self.connection, upstream)
                while readable := select.select(endpoints, [], [], 2)[0]:
                    for sock in readable:
                        data = sock.recv(16384)
                        if not data:
                            return
                        (upstream if sock is self.connection else self.connection).sendall(data)
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Tunnel) as proxy:
        proxy.daemon_threads = True
        thread = Thread(target=proxy.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield proxy.server_address[1], count
        finally:
            proxy.shutdown()
            thread.join()


class TransportTest(unittest.TestCase):
    def call(self, gateway, opener, scenario):
        config = build_config(ROOT/"config.luna.json")
        config["timeout_seconds"] = .20
        result = {}
        with patch.dict(os.environ, OPENAI_BASE_URL=gateway, OPENAI_API_KEY="local-fixture-key"):
            vision = Vision(config, {}, None)
            vision.opener = opener
            if scenario == "ok":
                self.assertEqual(vision.complete([], result), "{}")
            else:
                expected = FAULTS[scenario][0] if scenario in FAULTS else "model_http_error"
                with self.assertRaises(AuditError) as failure:
                    vision.complete([], result)
                self.assertEqual(failure.exception.code, expected)
        self.assertEqual(result["call_count"], 1)
        self.assertNotIn("local-fixture-key", json.dumps(result))
        return result

    def check_scenario(self, result, mode, scenario, tls=False):
        self.assertEqual(result["transport"]["route"], mode)
        phases = result["transport"]["stages"]
        self.assertEqual(phases["send_request"]["status"], "completed")
        self.assertEqual(phases["tls"]["status"], "completed" if tls else "not_applicable")
        self.assertEqual(phases["proxy_connect"]["status"], "completed" if mode == "https_tunnel" else "not_applicable")
        if scenario in FAULTS:
            _code, stage, status, kind = FAULTS[scenario]
            self.assertEqual(result["transport"]["failure_stage"], stage)
            self.assertGreaterEqual(phases[stage]["ms"], 0)
            self.assertEqual(phases[stage]["status"], "error")
            self.assertEqual(result.get("http_status"), status)
            self.assertEqual(result["transport_exception"], kind)
            self.assertIsNone(result.get("usage"))
        else:
            self.assertEqual(result["usage"], USAGE)
            self.assertEqual(result["request_id"], "req_local_fixture")
            self.assertEqual(result["http_status"], 422 if scenario == "http_error" else 200)
            self.assertIsNone(result["transport"]["failure_stage"])

    def test_direct_loopback_disconnect_timeout_truncated_and_usage(self):
        for scenario in (*FAULTS, "ok", "http_error"):
            with self.subTest(scenario=scenario), local_gateway(scenario) as (port, calls):
                result = self.call(f"http://127.0.0.1:{port}/v1", StagedOpener(use_proxy=False), scenario)
                self.check_scenario(result, "direct", scenario)
                self.assertEqual(calls, ["/v1/chat/completions"])

    @unittest.skipUnless(shutil.which("openssl"), "requires openssl for a trusted local TLS fixture")
    def test_https_tunnel_uses_the_same_observation_phases(self):
        with TemporaryDirectory() as temp:
            cert, key = (Path(temp)/name for name in ("cert.pem", "key.pem"))
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
                            "-days", "1", "-keyout", str(key), "-out", str(cert)],
                           check=True, capture_output=True)
            server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server.load_cert_chain(cert, key)
            client = ssl.create_default_context(cafile=str(cert))
            with local_gateway("ok", (server, client)) as (port, calls):
                direct = self.call(f"https://localhost:{port}/v1",
                                   StagedOpener(use_proxy=False, context=client), "ok")
                self.check_scenario(direct, "direct", "ok", tls=True)
                self.assertEqual(calls, ["/v1/chat/completions"])
            for scenario in (*FAULTS, "ok"):
                with self.subTest(scenario=scenario), local_gateway(scenario, (server, client)) as (port, calls):
                    with local_tunnel(port) as (proxy, connections), patch("transport.proxy_bypass", return_value=False), \
                            patch("transport.getproxies", return_value={"https": f"http://127.0.0.1:{proxy}"}):
                        result = self.call(f"https://localhost:{port}/v1", StagedOpener(context=client), scenario)
                        self.check_scenario(result, "https_tunnel", scenario, tls=True)
                        self.assertEqual(connections, [1])
                    self.assertEqual(calls, ["/v1/chat/completions"])


class AttemptRecoveryTest(unittest.TestCase):
    def test_interruption_preserves_prior_result_and_resumes_without_redelivery(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, OPENAI_API_KEY="local-fixture-key"):
            folder = Path(temp)
            tasks = {}
            for i in range(36):
                uid = f"fixture-{i}"
                tasks[uid] = dict(audit_unit_id=uid, rule_id="R041", rule_version="3.0",
                                  sample_id=uid, review_date="2031-01-01", metadata={}, materials=[])
            write_rows(folder/"tasks.jsonl", tasks.values())
            write_json(folder/"manifest.json", {"files":{}, "task_ids":list(tasks), "cap_usd":dollars(CAP_NANODOLLARS)})
            received = []
            version = "sha256:offline-test"
            def perform(task, _folder):
                uid = task["audit_unit_id"]
                received.append(uid)
                persist(folder/"requests"/f"{uid}.json", {"test_only":True})
                stub.vision.opener.sent = True
                if uid == "fixture-1":
                    raise KeyboardInterrupt
                event = dict(http_status=200, usage=USAGE, call_count=1)
                head = {k:task[k] for k in ("audit_unit_id", "rule_id", "rule_version")}
                prediction = dict(head, label="pass", applicability="not_applicable", reason_code="rule_not_applicable",
                                  evidence=[], execution_status="completed", reason="本机模拟", latency_ms=0,
                                  cost_units=None, artifact_version=version,trace_id=uid)
                trace = dict(head, calls=[event], call_count=1)
                return prediction, trace, None, None
            stub = SimpleNamespace(version=version, policy={"rules":{"R041@3.0":{"review_mode":"multi_page"}}},
                                   vision=SimpleNamespace(config={"model":"gpt-6-luna","token_limit_field":"max_completion_tokens","max_tokens":2048}),
                                   audit=perform)
            with patch("run_paid_36.Auditor", return_value=stub), patch("run_paid_36.request_content", return_value=[]):
                # execute sets the model URL but the stub never invokes a network transport.
                with self.assertRaises(KeyboardInterrupt):
                    execute(folder)
                prior = read_json(folder/"attempts/fixture-0.json")
                self.assertEqual(read_json(folder/"attempts/fixture-1.json")["status"], "started")
                execute(folder, resume_interrupted=True)
            result = read_json(folder/"attempts/fixture-1.json")
            self.assertEqual(read_json(folder/"attempts/fixture-0.json"), prior)
            self.assertEqual(received, list(tasks))
            self.assertEqual(result["prediction"]["error_code"], "interrupted_attempt")
            report = read_json(folder/"resource-report.json")
            self.assertEqual((report["planned_tasks"], report["recorded_results"], report["calls"]), (36,36,36))
            self.assertEqual(report["total"]["usage_unknown_calls"], 1)
            self.assertEqual(report["total"]["unknown_usage_reserve_usd"], dollars(cost(128,2048)))
            refs=[{k:t[k] for k in ("audit_unit_id","rule_id","rule_version")}|
                  {"label":"pass","applicability":"not_applicable"} for t in tasks.values()]
            out=[read_json(folder/"attempts"/f"{uid}.json")["prediction"] for uid in tasks]
            score=metric(refs,out,index_inputs(list(tasks.values())),{"R041@3.0":version})
            self.assertEqual((score["all"],score["correct"],score["error"],score["missing"]),(36,35,1,0))
