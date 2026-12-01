"""Offline review of readable identifier boxes in archived single-image evidence."""
import argparse
import csv
import io
import json
import math
from pathlib import Path
import re
import subprocess

from protocol.artifact_hash import digest_bytes
from protocol.contracts import bbox_ok, read_rows
from vision import material_image, write_json


def identifiers(trace):
    review = trace.get("structured_review", {})
    for page in review.get("facts", []):
        if review["schema"] == "occlusion_pages":
            fields = page["anchors"]
        elif review["schema"] == "model_pages":
            # Inventory-based decisions already cite the carrier area or source page.
            fields = [page[kind] for kind in ("package", "tag") if "coverage" not in page[kind]]
        else:
            continue
        for field in fields:
            if field["status"] == "readable" and bbox_ok(field.get("bbox")):
                yield page["material_id"], page["page_index"], field
    if trace.get("rule_id") == "R042":
        for fact in trace.get("parameter_check", {}).get("facts", []):
            value = fact.get("value")
            if (fact["field"] == "production_date" and fact["status"] == "readable"
                    and isinstance(value,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value)
                    and bbox_ok(fact.get("bbox"))):
                yield fact["material_id"], fact["page_index"], fact


    if trace.get("rule_id") == "R048":
        for page in trace.get("certificate_check",{}).get("facts",[]):
            for field in page["fields"].values():
                value = field.get("value")
                if (field["status"]=="readable" and isinstance(value,str)
                        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value)
                        and bbox_ok(field.get("bbox"))):
                    yield page["material_id"],page["page_index"],field


def read_words(raw):
    proc = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11", "tsv"],
                          input=raw, capture_output=True, check=True, timeout=20)
    lines = {}
    for row in csv.DictReader(io.StringIO(proc.stdout.decode()), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] != "5" or not row["text"].strip():
            continue
        line = tuple(row[k] for k in ("block_num", "par_num", "line_num"))
        x, y, w, h = [int(row[k]) for k in ("left","top","width","height")]
        lines.setdefault(line, []).append((row["text"], (x,y,x+w,y+h)))
    return lines


def intersections(lines, value, original):
    left, top, right, bottom = original
    return [(words, box) for words in lines.values() for token, box in words
            if token == value and left < box[2] and right > box[0]
            and top < box[3] and bottom > box[1]]


def refine(lines, value, original, width, height):
    left, top, right, bottom = original
    matches = intersections(lines, value, original)
    if len(matches) != 1:
        return "needs_review", original
    words, (x,y,r,b) = matches[0]
    if x >= left and y >= top and r <= right and b <= bottom:
        return "contains_identifier", original
    # Include contiguous preceding words on this OCR line (field name and punctuation).
    edge = x
    for _, bounds in sorted(words, key=lambda word: word[1][2], reverse=True):
        if bounds[2] > edge:
            continue
        if edge - bounds[2] > b-y or min(b,bounds[3]) <= max(y,bounds[1]):
            break
        edge = bounds[0]
        y, b = min(y,bounds[1]), max(b,bounds[3])
    result = [max(0,min(left,edge-2)), max(0,min(top,y-2)),
              min(width,max(right,r+2)), min(height,max(bottom,b+2))]
    return "expanded_from_source", result


def pixels(box, width, height):
    return [math.floor(box[0]*width), math.floor(box[1]*height),
            math.ceil(box[2]*width), math.ceil(box[3]*height)]


def reconcile(evidence, trace, source_images):
    """Expand only a cited, exactly transcribed identifier on the image sent to the model."""
    details = []
    ocr_pages = {}
    for mid, page, field in identifiers(trace):
        value, box = field.get("value"), field["bbox"]
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,119}", value):
            continue
        matches = [row for row in evidence if row["material_id"] == mid and row["page_index"] == page
                   and row.get("bbox") == box and re.search(r"(?<![A-Za-z0-9._/-])"
                       + re.escape(value) + r"(?![A-Za-z0-9._/-])", row["fact"])]
        if not matches:
            continue
        key = (mid, page)
        row = dict(material_id=mid, page_index=page, value=value, model_bbox=box, final_bbox=box,
                   status="source_page_unavailable")
        details.append(row)
        raw = source_images.get(key)
        if raw is not None:
            row["source_sha256"] = digest_bytes(raw)
        if raw is not None and key not in ocr_pages:
            try:
                from PIL import Image
                with Image.open(io.BytesIO(raw)) as image:
                    width, height = image.size
                if width * height > 25_000_000:
                    raise ValueError("OCR page too large")
                ocr_pages[key] = (read_words(raw), width, height)
            except (ImportError, OSError, ValueError, subprocess.SubprocessError, KeyError):
                ocr_pages[key] = None
        if raw is not None:
            verified = ocr_pages[key]
            if verified is None:
                row["status"] = "ocr_unavailable"
            else:
                lines, width, height = verified
                old = pixels(box, width, height)
                candidates = intersections(lines, value, old)
                if len(candidates) != 1:
                    row["status"] = "multiple_intersections" if candidates else "no_intersection"
                else:
                    status, new = refine(lines, value, old, width, height)
                    row.update(status=status, original_pixels=old, final_pixels=new)
                    if status == "expanded_from_source":
                        refined = [new[0]/width, new[1]/height, new[2]/width, new[3]/height]
                        row["final_bbox"] = refined
                        for item in matches:
                            item["bbox"] = refined
        if trace.get("rule_id")=="R048":
            for item in matches:
                # An exact source match is required before using a tight date box.
                if row["status"] not in {"contains_identifier","expanded_from_source"}:
                    item.pop("bbox",None)
                    item["fact"] += "（日期定位未确认，请查整张源页）"
                    row["final_bbox"] = None
    if details:
        trace["identifier_localization"] = details


def review_run(run, out):
    from PIL import Image

    traces = {row["trace_id"]: row for row in read_rows(run/"predictions.jsonl.trace.jsonl", False)}
    tasks = {row["audit_unit_id"]: row for row in read_rows(run/"tasks.jsonl", False)}
    report = []
    for pred in read_rows(run/"predictions.jsonl", False):
        uid = pred["audit_unit_id"]
        materials = {(m["material_id"],m["page_index"]):m for m in tasks[uid]["materials"]}
        trace = traces[pred["trace_id"]]
        if trace["audit_unit_id"] != uid:
            raise ValueError("Trace/unit mismatch")
        for mid, page, field in identifiers(trace):
            value, box = field["value"], field["bbox"]
            if not any(e["material_id"] == mid and e["page_index"] == page and
                       e.get("bbox") == box and value in e["fact"] for e in pred["evidence"]):
                continue
            raw, _ = material_image(run, materials[mid,page])
            with Image.open(io.BytesIO(raw)) as image:
                w,h = image.size
                old = pixels(box, w, h)
                status, new = refine(read_words(raw),value,old,w,h)
                row = dict(audit_unit_id=uid, trace_id=pred["trace_id"], material_id=mid, page_index=page,
                           value=value, status=status, model_bbox=box, original_pixels=old, review_pixels=new)
                if status == "expanded_from_source":
                    stem = f"crop-{len(report)+1}"
                    for tag, coords in (("original",old),("review",new)):
                        image.crop(coords).save(out/f"{stem}-{tag}.png")
                    row["review_crop"] = f"{stem}-review.png"
                    row["review_bbox"] = [new[0]/w,new[1]/h,new[2]/w,new[3]/h]
                report.append(row)
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run", required=True,type=Path)
    cli.add_argument("--out", required=True,type=Path)
    args = cli.parse_args()
    args.out.mkdir(parents=True,exist_ok=False)
    report = review_run(args.run,args.out)
    write_json(args.out/"identifier-boxes.json",report)
    print(json.dumps([row["status"] for row in report]))
