"""Expose source-bound advanced observations to the shared annotation resolver."""
import re
from decisions import clean

from certificate_rules import NAMES as CERTIFICATE_NAMES
from numeric_rules import LABELS as QUANTITY_NAMES
from protocol.contracts import bbox_ok


def reading(names, field, kind="field"):
    state, value = field.get("status"), field.get("value")
    if state in {"unreadable","occluded"}:
        return {"names":names,"value":None,"status":"unreadable","bbox":field.get("bbox"),"kind":kind}
    if state!="readable" or not isinstance(value,str) or not value.strip():
        return None
    status="value"
    if any(name in ("材料编号","首页材料编号") for name in names) and kind=="qlab" and not re.fullmatch(r"QLAB-[0-9]{6}",value.strip()):
        status="invalid_value"
    return {"names":names,"value":value,"status":status,"bbox":field.get("bbox"),"kind":kind}


def validated_regions(task, trace):
    """Only validated response facts are eligible. Verdicts and prose evidence never substitute for text."""
    review = trace.get("structured_review", {})
    schema=review.get("schema")
    for page in review.get("facts",[]):
        if schema=="model_identity_pages":
            yield page,reading(("主型号","型号"),page["primary"])
        elif schema=="batch_pages":
            yield page,reading(("批次号","批次"),page["batch"])
        elif schema=="text_pages":
            for line in page["lines"]:
                yield page, reading(("文案","提示语","标语"), dict(line,status="readable",value=line["text"]), "line")
        elif schema=="occlusion_pages":
            name=task["metadata"].get("target_field")
            if name:
                yield page, reading((name,),page["target"])
            for anchor in page["anchors"]:
                yield page, reading((anchor["name"],),anchor)
        elif schema=="label_pages":
            for label in page["labels"]:
                yield page, reading(("型号",),label["model"])
                yield page, reading(("材料编号",),label["number"])
        elif schema=="model_pages":
            for carrier,title in (("package","外包装"),("tag","附签")):
                scan = page[carrier]
                if "coverage" in scan:
                    from advanced_facts import scan_location
                    state, value, _ = scan_location(scan, carrier)
                    if state == "readable":
                        for line in scan["fields"]:
                            if (clean(line["name"]).rstrip(":").strip() == "型号"
                                    and line["value"].strip() == value):
                                yield page, reading(("型号", title+"型号"), dict(line, status=state), carrier)
                elif scan.get("status") != "readable" or clean(scan.get("field_name")).rstrip(":").strip() == "型号":
                    yield page, reading(("型号",title+"型号"),scan,carrier)
    for page in trace.get("certificate_check",{}).get("facts",[]):
        for field, value in page["fields"].items():
            tag=CERTIFICATE_NAMES[field]
            yield page, reading((tag,),value)
    for fact in trace.get("parameter_check",{}).get("facts",[]):
        name=QUANTITY_NAMES.get(fact["field"])
        if name:
            names=(name,fact["name"]) if fact.get("name") else (name,)
            yield fact, reading(names,fact)
    for fact in trace.get("weight_check",{}).get("weights",[]):
        if not isinstance(fact,dict):
            continue
        raw_value=fact.get("value")
        if isinstance(raw_value,(str,int,float)) and fact.get("unit"):
            yield fact, reading(("标称重量","重量"),dict(fact,status="readable",value=f"{raw_value} {fact['unit']}"))


def source_pages(task, trace):
    pages={(m["material_id"],m["page_index"]):(m,{"annotation_regions":[]}) for m in task["materials"]}
    corrections={(x["material_id"],x["page_index"],tuple(x["model_bbox"]),x["value"]):x["final_bbox"]
                 for x in trace.get("identifier_localization",[]) if bbox_ok(x.get("model_bbox"))}
    for page, fact in validated_regions(task,trace):
        if fact is None or not bbox_ok(fact["bbox"]):
            continue
        ref=page.get("material_id"),page.get("page_index")
        if ref not in pages:
            continue
        correction=(*ref,tuple(fact["bbox"]),fact["value"])
        if correction in corrections:
            fact["bbox"]=corrections[correction]
        if bbox_ok(fact["bbox"]) and fact not in pages[ref][1]["annotation_regions"]:
            pages[ref][1]["annotation_regions"].append(fact)
    return list(pages.values())


def region_answers(aim, regions, clean):
    quoted=[clean(word) for word in re.findall(r'[“「"]([^”」"]+)[”」"]',aim)]
    for fact in regions:
        value=clean(fact["value"]) if fact["value"] is not None else None
        if quoted and value not in quoted:
            continue
        if not quoted and not any(clean(name) in aim for name in fact["names"]):
            if fact["kind"]!="line" or not any(hint in aim for hint in ("文案","提示语","标语","句子","原文")):
                continue
        if fact["kind"]=="line" and value is not None:
            han=bool(re.search(r"[\u3400-\u9fff]",value))
            latin=bool(re.search(r"[A-Za-z]",value))
            if ("中文" in aim and not han) or ("英文" in aim and not latin):
                continue
        elif fact["kind"]=="package" and "附签" in aim and "外包装" not in aim:
            continue
        elif fact["kind"]=="tag" and "外包装" in aim and "附签" not in aim:
            continue
        # These facts retain the value or observed text, without inventing unobserved punctuation.
        if "包含字段名" in aim and "不包含字段名" not in aim and fact["kind"]!="line" and value is not None:
            continue
        yield value,fact["status"],fact["bbox"]
