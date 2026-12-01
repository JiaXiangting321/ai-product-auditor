"""Make R010 and R014 decisions from source-bound, verbatim package observations."""
from datetime import date
import re
import unicodedata

from advanced_facts import bounded_list, outcome, page_facts, region, utf_text
from decisions import evidence, model
from unreadable_regions import refine_unreadable

PRIMARY="model_identity_pages"
BATCH="batch_pages"
STATES={"readable","missing","unreadable","unknown"}

SCHEMAS={
    "R010": (PRIMARY,"逐页逐字记录外包装 {material_id,page_index,primary,compatible}。两个字段都用 {status,value,bbox}，"
                    "primary.value 为主型号原文字符串，compatible.value 是可见兼容型号字符串数组。"
                    "status 只用 readable、unreadable（能确认字段存在、但读不全）、missing（完整清楚区域确实未见）、unknown。"
                    "后三种 value 为 null。bbox 为原页归一化 xyxy 或 null，缺失框引用可完整检查范围。"
                    "不要把兼容型号当主型号，不做型号归一化或替换 O/0、I/1。"),
    "R014": (BATCH,"逐页记录外包装 {material_id,page_index,batch:{status,value,bbox}}。"
                   "status 只用 readable、unreadable（字段存在但无法读全）、missing（整个规定范围可见而未见字段）或 unknown。"
                   "readable 的 value 逐字抄录整串批次号，保留数字、空格及连字符形状，即使文字看起来格式有误。"
                   "其他状态用 value=null。bbox 用归一化 xyxy 或 null。不要计算是否闰年。")
}


def readings(raw, task, rule, key, fields, *, source_images=None, localizations=None):
    for material, row in page_facts(raw,task,key,roles=("package_photos",)):
        if not row:
            yield {name:("unknown",None,evidence(material,f"该页{name}未获确认。",None,rule)) for name in fields.values()}
            continue
        page={}
        boxes = {field: region(row[field]) for field in fields}
        for field,name in fields.items():
            entry=row[field]
            state=entry["status"]
            value=entry.get("value")
            box=boxes[field]
            if state not in STATES or (state!="readable" and value is not None):
                raise ValueError("Invalid transcription state or value")
            if state=="readable":
                if field=="compatible":
                    value=[utf_text(v) for v in bounded_list(value)]
                    if not value:
                        raise ValueError("A readable compatible list needs visible values")
                    visible="、".join(value)
                else:
                    value=visible=utf_text(value)
                text=f"{name}：{visible}"
            elif state=="missing" and box is not None:
                text=f"完整检查区域未见{name}。"
            else:
                if state=="missing":
                    state="unknown"
                text=f"{name}不可读。" if state=="unreadable" else f"{name}未获确认。"
            if state == "unreadable" and source_images is not None:
                source_key = (material["material_id"], material["page_index"])
                model_box = box
                neighbors = [bbox for neighbor,bbox in boxes.items() if neighbor != field and bbox is not None]
                box, status = refine_unreadable(source_images.get(source_key), model_box, neighbors)
                if localizations is not None:
                    localizations.append(dict(material_id=source_key[0], page_index=source_key[1], field=field,
                                              model_bbox=model_box, final_bbox=box, status=status))
            page[name]=(state,value,evidence(material,text,box,rule))
        yield page


def fallback(task,rule):
    return [evidence(m,"未能确认外包装字段的可见范围。",None,rule) for m in task["materials"]]


def review_primary(raw, task, rule, *, source_images=None, localizations=None):
    fields={"primary":"主型号","compatible":"兼容型号"}
    pages=list(readings(raw,task,rule,PRIMARY,fields,source_images=source_images,localizations=localizations))
    present={"readable","unreadable"}
    known=[p for p in pages if all(p[f][0] in present for f in fields.values())]
    proofs=[entry[2] for page in pages for entry in page.values()] or fallback(task,rule)
    if not known:
        if pages and any(all(p[field][0]=="missing" for p in pages) for field in fields.values()):
            return outcome("pass","rule_not_applicable","完整检查范围确认包装没有同时列出主型号和兼容型号。",proofs,"not_applicable")
        return outcome("ambiguous","r010_scope_unknown","尚不能确认包装同时列出了主型号和兼容型号。",proofs,"unknown")
    declaration=model(task["metadata"].get("declared_model"))
    primaries=[page["主型号"] for page in known]
    visible={model(value) for status,value,_ in primaries if status=="readable"}
    if not declaration or not visible or len(visible)>1:
        return outcome("ambiguous","r010_primary_unknown","申报型号或主型号不可确认，或包装主型号之间存在冲突。",proofs)
    if visible!={declaration}:
        return outcome("reject","r010_primary_mismatch","可读主型号经规则归一化后与申报不一致。",proofs)
    return outcome("pass","r010_primary_match","可读主型号经规则归一化后与申报一致，兼容型号单独记录。",proofs)


def batch_issue(value):
    # The rule explicitly requires the source to use a literal ASCII hyphen.
    parts=value.split("-")
    if len(parts)!=2:
        return "format"
    day,serial=(unicodedata.normalize("NFKC",x) for x in parts)
    if not re.fullmatch(r"[0-9]{8}",day) or not re.fullmatch(r"[0-9]{3}",serial):
        return "format"
    try:
        date(int(day[:4]),int(day[4:6]),int(day[6:]))
    except ValueError:
        return "date"
    return None


def review_batch(raw, task, rule, *, source_images=None, localizations=None):
    fields=[p["批次号"] for p in readings(raw,task,rule,BATCH,{"batch":"批次号"},
                                      source_images=source_images,localizations=localizations)]
    proven=[(batch_issue(value),proof) for state,value,proof in fields if state=="readable"]
    for issue,message in (("format","批次号不符合 YYYYMMDD、半角连字符、三位数字流水号的结构。"),
                          ("date","批次号中的日期不是真实公历日期。")):
        if decisive:=[proof for flag,proof in proven if flag==issue]:
            return outcome("reject","r014_invalid_"+issue,message,decisive)
    if missing:=[proof for state,_,proof in fields if state=="missing"]:
        return outcome("reject","r014_batch_missing","清晰的完整检查范围内未见批次号。",missing)
    if not proven or any(state!="readable" for state,_,_ in fields):
        return outcome("ambiguous","r014_batch_unknown","尚不能读出所需包装上的完整批次号。",
                       [p for _,_,p in fields] or fallback(task,rule))
    return outcome("pass","r014_batch_valid","批次格式符合要求，日期为真实公历日期。",[proof for _,proof in proven])


CHECKS={"R010":review_primary,"R014":review_batch}
