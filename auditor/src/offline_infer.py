"""Run the normal infer entry point against explicitly bound local responses."""
import argparse
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import infer, load_tasks
from protocol.artifact_hash import digest_bytes
from protocol.contracts import strict_loads
from vision import Vision, material_image, read_json


def run(input_path, artifacts, out, responses):
    tasks = load_tasks(input_path)
    answers = read_json(responses)
    if tasks.keys() != answers.keys():
        raise ValueError("Offline response and task coverage disagree")
    sent_images = {}
    for uid, task in tasks.items():
        row = answers[uid]
        hashes = [digest_bytes(material_image(input_path.parent, m)[0]) for m in task["materials"]]
        if row["source"] not in ("synthetic_facts", "archived_real_response") or row["image_sha256"] != hashes:
            raise ValueError(f"Unbound offline response for {uid}")
        sent_images[uid] = hashes

    def complete(_vision, content, event):
        uid = strict_loads(content[1]["text"])["audit_unit_id"]
        hashes = [digest_bytes(base64.b64decode(item["image_url"]["url"].partition(",")[2], validate=True))
                  for item in content if item["type"]=="image_url"]
        if hashes != sent_images[uid]:
            raise ValueError("Actual infer images differ from the bound response")
        row=answers[uid]
        event.update(call_count=0, replay_source=row["source"])
        return row["response"] if isinstance(row["response"],str) else json.dumps(row["response"],ensure_ascii=False)

    with patch.object(Vision,"complete",complete):
        infer(SimpleNamespace(input=input_path,artifacts=artifacts,out=out))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("input","artifacts","out","responses"):
        parser.add_argument("--"+name,type=Path,required=True)
    args=parser.parse_args()
    run(args.input,args.artifacts,args.out,args.responses)
