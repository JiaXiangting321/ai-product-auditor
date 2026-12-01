"""Program decisions for source-bound certificate observations."""
from decisions import calendar, clean, evidence, model
from protocol.contracts import bbox_ok


SCHEMA = "certificate_facts"
FIELDS = {
    "R043": ("home_number",), "R044": ("start", "end"), "R045": ("covered_models",),
    "R046": ("void_mark",), "R047": ("document_version",), "R048": ("issued", "start", "end"),
}
NAMES = {"home_number":"首页材料编号", "start":"有效起始日", "end":"有效截止日", "covered_models":"覆盖型号",
         "void_mark":"作废标记", "document_version":"文件版本", "issued":"签发日"}
INSTRUCTIONS = {
    "R043": "另返回 first_page 为 yes、no 或 unknown，依据证明文件首页身份。图片源页索引不能替代文档印刷页码。"
            "home_number 只记录文档首页的材料编号字段。空值显式转录为空字符串，不能用文件名、二维码或页脚编号替代。",
    "R044": "start、end 分别取证明文件的有效起始日和截止日，逐字抄录，不校正非法日期。",
    "R045": "covered_models 的可读 value 为完整列表，逐项返回 {text,kind}。kind 为 model、series、wildcard 或 all。"
            "列表局部遮挡时记 unreadable，不能补齐。",
    "R046": "void_mark 的可读 value 为实际标记原文。完整检查范围未见标记时用 missing，模糊标记用 unreadable。",
    "R047": "document_version 只抄证明文件的版本字段，保留点号、大小写等。",
    "R048": "issued 是证明文件签发日，start、end 是有效起止日。撤回日期由任务申报提供，"
            "不可从图片补写。逐字抄录，不校正非法日期。",
}


def fact_schema(rule_id):
    if rule_id not in INSTRUCTIONS:
        return None
    keys = "、".join(FIELDS[rule_id])
    return SCHEMA, (f"逐个证明文件源页返回 {{material_id,page_index,fields}}。fields 中本规则检查 {keys}。"
        "每项为 {status,value,bbox}，status 为 readable、missing 或 unreadable，"
        "后两种状态 value 均为 null。missing 仅可用于完整检查范围无此字段，bbox 指该完整范围。"
        "每个框为归一化 xyxy 或 null。不把不同页的字段拼成一份证明。"+INSTRUCTIONS[rule_id])


def parse_reading(record, name, material, quote):
    state = record["status"]
    value = record.get("value")
    box = record.get("bbox")
    if state not in {"readable","missing","unreadable"} or (box is not None and not bbox_ok(box)):
        raise ValueError("Invalid certificate reading")
    if state != "readable":
        if value is not None:
            raise ValueError("Unresolved certificate data cannot supply a value")
        if state == "missing" and box is None:
            state = "unreadable"
        caption = "完整检查范围未见" if state=="missing" else "无法确认"
        proof = evidence(material,caption+NAMES[name]+"。",box,quote)
        if name=="home_number" and state=="missing":
            proof.pop("bbox",None)
            proof["fact"] += "请在整张首页核实检查范围。"
        return state,None,proof
    if name == "covered_models":
        if not isinstance(value,list) or not value or len(value)>50:
            raise ValueError("Expected the complete covered-model list")
        for item in value:
            if (item["kind"] not in {"model","series","wildcard","all"}
                    or not isinstance(item["text"],str) or not 0<len(clean(item["text"]))<=150):
                raise ValueError("Invalid covered-model entry")
        visible = "、".join(item["text"] for item in value)
    else:
        if not isinstance(value,str) or len(value)>240:
            raise ValueError("Invalid certificate field text")
        visible = value if clean(value) else "（空白）"
    return state,value,evidence(material,f"{NAMES[name]}：{visible}",box,quote)


def read_pages(raw,task,rule):
    rid, quote = rule["rule_id"],rule["rule_text"]
    pages = {(m["material_id"],m["page_index"]):m for m in task["materials"] if m["role"]=="certificate_pages"}
    rows = raw[SCHEMA]
    if not isinstance(rows,list) or len(rows)>len(pages):
        raise ValueError("Invalid certificate page array")
    by_page = {}
    for row in rows:
        ref = row["material_id"],row["page_index"]
        if type(ref[1]) is not int or ref not in pages or ref in by_page:
            raise ValueError("Unknown or duplicate certificate source")
        fields = row["fields"]
        if not isinstance(fields,dict) or fields.keys()-set(FIELDS[rid]):
            raise ValueError("Unknown certificate field")
        first = row.get("first_page","unknown")
        if first not in {"yes","no","unknown"}:
            raise ValueError("Invalid first-page identification")
        by_page[ref] = first,{name:parse_reading(f,name,pages[ref],quote) for name,f in fields.items()}
    return by_page,pages


def readings(fields,names):
    result = [fields.get(name,("unreadable",None,None)) for name in names]
    return result,[item[2] for item in result if item[2] is not None]


def interval(fields,day):
    dates,proofs = readings(fields,("start","end"))
    if any(s=="missing" or (s=="readable" and calendar(v) is None) for s,v,_ in dates):
        return "reject","证明的有效期字段已确认缺失或日期非法。",proofs
    start,end = [calendar(value) for _,value,_ in dates]
    if start is not None and end is not None and start>end:
        return "reject","有效起始日晚于截止日。",proofs
    if day is not None and ((start is not None and day<start) or (end is not None and day>end)):
        return "reject","审核基准日超出证明有效期。",proofs
    if start is None or end is None or day is None:
        return "ambiguous","尚不能确认有效起止日与任务审核基准日的关系。",proofs
    return "pass","审核基准日位于有效闭区间内。",proofs


def choose(results):
    priority = {"reject":0,"ambiguous":1,"pass":2}
    return min(results,key=lambda row:priority[row[0]])


def finish(rule,label,reason,proofs,applicability="applicable"):
    return dict(label=label,applicability=applicability,reason=reason,evidence=proofs,
                reason_code="rule_not_applicable" if applicability=="not_applicable" else rule["rule_id"].lower()+"_"+label)


def on_page(rule,fields,task):
    rid = rule["rule_id"]
    day = calendar(task["review_date"])
    if rid=="R044":
        return interval(fields,day)
    if rid=="R048":
        ((state,value,_),),proofs = readings(fields,("issued",))
        withdrawal = calendar(task["metadata"]["withdrawal_date"])
        issued = calendar(value) if state=="readable" else None
        if withdrawal is None or issued is None:
            return "ambiguous","撤回日或签发日无法确认是合法日期。",proofs
        if withdrawal<issued:
            return "ambiguous","任务撤回日早于证明签发日。",proofs
        if day is None:
            return "ambiguous","任务审核基准日无效。",proofs
        if day>=withdrawal:
            period,period_proofs = readings(fields,("start","end"))
            start,end = [calendar(v) if status=="readable" else None for status,v,_ in period]
            same_day = "恰为" if day==withdrawal else "晚于"
            reason = f"任务审核基准日 {day} {same_day}任务撤回日 {withdrawal}，当天起驳回。"
            if start is not None and end is not None and start<=day<=end:
                reason += f"证明有效期截止日为 {end}，审核日仍在原有效期内。"
            return "reject",reason,proofs+period_proofs
        label,reason,period_proofs = interval(fields,day)
        return label,f"审核基准日早于任务撤回日 {withdrawal}。"+reason,proofs+period_proofs

    ((state,value,_),),proofs = readings(fields,FIELDS[rid])
    if rid=="R046":
        if state=="readable" and clean(value)=="作废":
            return "reject","证明有清晰作废标记。",proofs
        if state=="missing" or (state=="readable" and clean(value)=="未作废"):
            return "pass","核验范围未见清晰作废标记。",proofs
        return "ambiguous","无法确认是否存在作废标记。",proofs
    if state=="missing" or (state=="readable" and value==""):
        return "reject","完整检查范围内缺少所需非空字段。",proofs
    if state!="readable":
        return "ambiguous","所需证明字段不可读或检查范围不完整。",proofs
    if rid=="R043":
        if not clean(value):
            return "reject","证明首页材料编号为空。",proofs
        return "pass","证明首页有非空材料编号字段。",proofs
    if rid=="R047":
        required = clean(task["metadata"].get("required_document_version"))
        if not required:
            return "ambiguous","任务未提供可比较的指定文件版本。",proofs
        actual = clean(value)
        return ("pass","证明版本与申报完全一致。",proofs) if actual==required else (
            "reject","文件版本与申报指定版本不一致。",proofs)
    disallowed = any(item["kind"]!="model" or clean(item["text"])=="全部型号"
                     or any(c in clean(item["text"]) for c in "*?") for item in value)
    if disallowed:
        return "reject","覆盖型号包含通配符、系列名或非逐项列举。",proofs
    declared = model(task["metadata"].get("declared_model"))
    if not declared:
        return "ambiguous","任务未提供可比较的申报型号。",proofs
    if declared not in {model(item["text"]) for item in value}:
        return "reject","完整覆盖型号列表未列明申报型号。",proofs
    return "pass","覆盖型号完整列举并包含申报型号。",proofs


def review_certificate(raw,task,rule,trace):
    observed,materials = read_pages(raw,task,rule)
    rid = rule["rule_id"]
    trace["certificate_check"] = {"facts":raw[SCHEMA],"rule_id":rid}
    if rid=="R048" and task["metadata"].get("withdrawal_date") is None:
        return finish(rule,"pass","任务未提供撤回日，本条不适用。",[],"not_applicable")
    results = []
    for ref in materials:
        first,fields = observed.get(ref,("unknown",{}))
        if rid=="R043" and first!="yes":
            continue
        if not fields and rid!="R046":
            continue
        results.append(on_page(rule,fields,task))
        if rid=="R043" and fields.get("home_number",(None,))[0]=="missing":
            model_box = next(row["fields"]["home_number"]["bbox"] for row in raw[SCHEMA]
                             if (row["material_id"],row["page_index"])==ref)
            trace["certificate_check"].setdefault("localization",[]).append(dict(
                material_id=ref[0],page_index=ref[1],model_bbox=model_box,final_bbox=None,
                status="whole_first_page_for_absence"))
    if results:
        label,reason,proofs = choose(results)
        if label == "ambiguous":
            proofs = [proof for state,_,citations in results if state=="ambiguous" for proof in citations]
    else:
        label,reason,proofs = "ambiguous","无法确认需要审核的证明页。",[]
    if not proofs:
        proofs = [evidence(m,"所提交材料未能确认决定性字段。",None,rule["rule_text"])
                  for m in task["materials"]]
    return finish(rule,label,reason,proofs)
