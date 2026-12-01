"""Scoped loopback OpenAI-compatible fixture gateway for executable CLI validation."""
import base64
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

ROOT=Path(__file__).resolve().parents[1]


def read(p):
    return json.loads(p.read_text())


@contextmanager
def gateway(mapfile, events):
    fixtures=read(mapfile)
    prompts=read(ROOT/"src/prompts.json")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            try:
                if self.path!="/v1/chat/completions":
                    raise ValueError("unexpected endpoint")
                length=int(self.headers["Content-Length"])
                if not 0<length<32*1024*1024:
                    raise ValueError("unexpected request size")
                request=json.loads(self.rfile.read(length))
                content=request["messages"][0]["content"]
                hashes=[sha256(base64.b64decode(x["image_url"]["url"].split(",",1)[1],validate=True)).hexdigest()
                        for x in content if x["type"]=="image_url"]
                if len(content)>2:
                    task=json.loads(content[1]["text"])
                    uid=task["audit_unit_id"]
                    rule=task["rule_id"]
                    identity=json.JSONDecoder().raw_decode(content[0]["text"].split("本任务指定的版本与原文\n",1)[1])[0]
                    row=fixtures["advanced"][uid]
                    if hashes!=row["image_sha256"] or identity["rule_id"]!=rule or identity["rule_version"]!=task["rule_version"]:
                        raise ValueError("wrong source or rule binding")
                    if "expected_identity" in row and identity!=row["expected_identity"]:
                        raise ValueError("wrong frozen original")
                    roles=[{k:v for k,v in json.loads(n["text"]).items() if k not in ("image_width","image_height")} for n in content[2::2]]
                    if roles!=[{k:m[k] for k in ("material_id","page_index","role")} for m in task["materials"]]:
                        raise ValueError("material headers mismatch")
                    events.append(dict(audit_unit_id=uid,rule_id=rule,rule_version=task["rule_version"],
                         image_sha256=hashes,roles=roles,source=row["source"]))
                else:
                    rule,=[key for key in ("B001","R050") if content[0]["text"].endswith(prompts[key])]
                    row=fixtures["pages"][f"{rule}/{hashes[0]}"]
                    events.append(dict(rule_id=rule,image_sha256=hashes,source=row["source"]))
                events[-1]["request_config"] = {k:v for k,v in request.items() if k not in ("messages",)}
                content=row["response"]
                if not isinstance(content,str):
                    content=json.dumps(content,ensure_ascii=False)
                value={"model":request["model"],"choices":[{"message":{"content":content},"finish_reason":"stop"}]}
                self.reply(200,value)
            except (KeyError,TypeError,ValueError,AttributeError,IndexError) as exc:
                events.append({"error":type(exc).__name__,"message":str(exc)})
                self.reply(422,{"error":{"code":"fixture_mismatch"}})

        def reply(self, status, value):
            result=json.dumps(value,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
        thread=Thread(target=server.serve_forever,kwargs={"poll_interval":0.05},daemon=True)
        thread.start()
        env={k:v for k,v in os.environ.items() if k.lower() not in
             ("openai_api_key","openai_base_url","http_proxy","https_proxy","all_proxy","no_proxy")}
        env.update(OPENAI_API_KEY="rc1-loopback",OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
                   NO_PROXY="127.0.0.1",PYTHONDONTWRITEBYTECODE="1")
        try:
            yield env
        finally:
            server.shutdown()
            thread.join(timeout=5)


def run(mapfile, args, events):
    with gateway(mapfile,events) as env:
        subprocess.run(["bash",str(ROOT/"run.sh"),*map(str,args)],env=env,check=True)
    if any("error" in e for e in events):
        raise ValueError("Mock gateway detected a contract or source mismatch")


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--map",type=Path,required=True)
    parser.add_argument("--events",type=Path,required=True)
    parser.add_argument("command",nargs=argparse.REMAINDER)
    args=parser.parse_args()
    event_log=[]
    try:
        run(args.map,args.command,event_log)
    finally:
        args.events.write_text(json.dumps(event_log,ensure_ascii=False,indent=2)+"\n")
