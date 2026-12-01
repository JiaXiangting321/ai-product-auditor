"""Loopback fixture gateway for transport and browser acceptance. Never uses public answers."""
import argparse
import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from threading import Thread
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import ROOT, build
from fixtures import fixture_files
from server import serve_local
from vision import write_json, write_rows


@contextmanager
def gateway(responses, token_limit_field="max_tokens"):
    token_limit_fields = {"max_tokens", "max_completion_tokens"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = payload["messages"][0]["content"]
            image = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1], validate=True)
            facts = responses.get(image)
            if (facts is None or self.path != "/v1/chat/completions" or payload["model"] != "synthetic-fixture"
                    or content[1]["image_url"]["detail"] != "high"
                    or self.headers.get("Authorization") != "Bearer local-test-only"
                    or payload.keys() & token_limit_fields != {token_limit_field}
                    or payload[token_limit_field] != 10000
                    or payload.get("response_format") != {"type": "json_object"}):
                self.send_error(422)
                return
            body = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(facts)}}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 20}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def prepare(run, token_limit_field="max_tokens"):
    tasks, responses = fixture_files(run)
    input_path = run / "tasks.jsonl"
    write_rows(input_path, tasks)
    config = run / "config.json"
    write_json(config, {"model": "synthetic-fixture", "token_limit_field": token_limit_field})
    build(SimpleNamespace(rules=ROOT / "data" / "rules.jsonl", config=config, out=run / "build"))
    return tasks, responses, input_path


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--port", type=int, default=8011)
    args = cli.parse_args()
    _, responses, input_path = prepare(args.out)
    with gateway(responses) as url:
        os.environ.update(OPENAI_BASE_URL=url, OPENAI_API_KEY="local-test-only")
        serve_local(args.out, input_path, args.port)


if __name__ == "__main__":
    main()
