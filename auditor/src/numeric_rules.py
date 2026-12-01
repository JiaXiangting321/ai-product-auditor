"""F07 compiled parameters, exact calculations, and material-bound observations."""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
import re

from decisions import calendar, clean, evidence
from response_diagnostics import ResponseFieldError
from protocol.contracts import bbox_ok


FAMILY = {f"R{i:03}" for i in range(37, 43)}
DECIMAL = re.compile(r"[+-]?(?:[0-9]{1,40}(?:\.[0-9]{1,40})?|\.[0-9]{1,40})")
QUANTITY_FACTS = ("parameter_facts",
    "逐项返回 {field,status,value,unit,material_id,page_index,bbox}。status 为 readable、unreadable 或 missing。"
    "readable 抄录原值（十进制或日期使用字符串），数量填原单位。missing 和 unreadable 的 value 填 null，"
    "没有读到单位时填 null，不推断或换算；"
    "missing 仅在规定区域完整可见时使用，框为完整检查范围。bbox 归一化 xyxy 或 null。")
OBSERVATIONS = {
    "R037": "field 为 capacity，来自包装容量行。",
    "R038": "field 为 net 或 gross，分别对应净重和总重；不要互换。",
    "R039": "field 为 lower 或 upper，分别对应可调高度下端和上端。只记录可读的端点，两个端点可以引用同一行。",
    "R040": "field 为 ratio。可读项的 name 填包装上的完整类别名；类别名未见或不可读时填 null。"
            "只有包装明确印出 0% 时才能转录 0。不同材料的相同类别照原样记录。",
    "R042": None,  # Its independently versioned extraction prompt lives in rule_prompts/.
}
LABELS = {"capacity":"包装容量", "net":"净重", "gross":"总重", "lower":"高度下端", "upper":"高度上端",
          "ratio":"填充物比例", "window_claim":"练习期限声明", "production_date":"生产日"}


def match(pattern, text):
    found = re.search(pattern, text)
    if not found:
        raise ValueError("F07 rule text does not match its supported numerical contract")
    return found


def compile_parameters(rule):
    rid, text = rule["rule_id"], rule["rule_text"]
    if rid == "R037":
        scale = int(match(r"1 L 等于 ([0-9]+) mL", text)[1])
        match(r"declared_capacity_ml 须一致.*不允许其他单位或额外误差", text)
        return dict(fields=["capacity"], units={"L":scale, "mL":1}, declaration="declared_capacity_ml",
                    tolerance=0)
    if rid == "R038":
        scale = int(match(r"仅允许 g 与 kg 按 ([0-9]+) 倍换算", text)[1])
        match(r"须为正数，且净重不大于总重", text)
        return dict(fields=["net","gross"], units={"g":1, "kg":scale}, minimum=0,
                    minimum_inclusive=False, equality_allowed=True)
    if rid == "R039":
        scale = int(match(r"只允许 cm 与 mm 按 ([0-9]+) 倍换算", text)[1])
        match(r"declared_height_cm，区间端点允许等于申报值", text)
        return dict(fields=["lower","upper"], units={"cm":scale,"mm":1}, declaration="declared_height_cm",
                    declaration_unit="cm", endpoints_inclusive=True)
    if rid == "R040":
        a,b,total = (int(n) for n in match(r"三类.*均在 ([0-9]+) 至 ([0-9]+) 之间，且合计恰好为 ([0-9]+)%", text).groups())
        match(r"不允许把缺失值当作零", text)
        return dict(fields=["ratio"], units={"%":1}, minimum=a, maximum=b, total=total, count=3)
    if rid == "R041":
        rate = int(match(r"相差不得超过较大值的 ([0-9]+)%", text)[1])
        match(r"换算为 g.*两个值均须大于零，恰好 [0-9]+% 允许", text)
        return dict(faces=["front","back"], units={"g":"1","克":"1","kg":"1000","千克":"1000","mg":"1/1000","毫克":"1/1000"},
                    denominator="larger", tolerance_percent=rate, endpoints_inclusive=True, minimum=0)
    if rid == "R042":
        claim, days = match(r"声明“([^”]+)”的样品，审核基准日期须不早于生产日且不晚于生产日加 ([0-9]+) 个自然日", text).groups()
        if int(re.search(r"[0-9]+", claim)[0]) != int(days):
            raise ValueError("F07 date claim and window disagree")
        return dict(fields=["window_claim","production_date"], claim=claim, calendar_days=int(days),
                    start_inclusive=True,end_inclusive=True)
    raise ValueError("Unknown F07 rule")


def number(value):
    """Parse the displayed decimal exactly. Reject bool, exponent spellings and non-finite values."""
    if isinstance(value, str):
        value = clean(value)
    elif type(value) in (int, float):
        value = str(value)
    if not isinstance(value, str) or not DECIMAL.fullmatch(value):
        raise ValueError("Invalid decimal observation")
    return Fraction(value)


def window(production, days):
    try:
        return production + timedelta(days=days)
    except OverflowError:
        return None


def compact_claim(text):
    return re.sub(r"(?<=[^0-9\s])\s+(?=[0-9])|(?<=[0-9])\s+(?=[^0-9\s])", "", clean(text))


def claim_body(text):
    """Permit a known field caption while still matching the entire statement."""
    return re.sub(r"^使用声明\s*:\s*", "", compact_claim(text), count=1)


def outcome(label, reason, citations, code, applies="applicable"):
    return dict(label=label,applicability=applies,reason_code=code,reason=reason,evidence=citations)


def result_for(rule, label, reason, citations, suffix=None, applies="applicable"):
    return outcome(label,reason,citations, f"{rule['rule_id'].lower()}_{suffix or label}",applies)


def unconfirmed_pages(task, rule):
    return [evidence(material,"已提交的源页，未能转录可用于比较的完整事实。",None,rule["rule_text"])
            for material in task["materials"]]


def source_pages(task, roles):
    return {(m["material_id"], m["page_index"]): m for m in task["materials"] if m["role"] in roles}


def source_page(row, pages):
    key = (row["material_id"],row["page_index"])
    if type(key[1]) is not int or key not in pages:
        raise ValueError("Observation references an unknown or ineligible source page")
    box = row.get("bbox")
    if box is not None and not bbox_ok(box):
        raise ValueError("Invalid observation bbox")
    return pages[key],box


def observations(raw, task, rule):
    rule_id, params = rule["rule_id"], rule["numeric_policy"]
    roles = {"package_photos","instruction_photos"} if rule_id == "R042" else {"package_photos"}
    pages = source_pages(task,roles)
    records = raw["parameter_facts"]
    if not isinstance(records,list) or len(records)>80:
        raise ValueError("Invalid parameter observations")
    values = defaultdict(list)
    for row in records:
        field, state = row["field"],row["status"]
        if field not in params["fields"] or state not in {"readable","unreadable","missing"}:
            raise ValueError("Invalid field role or status")
        material, box = source_page(row,pages)
        value, unit = row.get("value"),row.get("unit")
        original_value = value
        name = row.get("name")
        if field == "ratio":
            if (state == "readable" or name is not None) and (
                    not isinstance(name,str) or not 0 < len(clean(name)) <= 120):
                raise ValueError("Ratio observations require a category name")
            name = clean(name) if name is not None else None
        if state == "readable":
            if not isinstance(value,str) or not 0 < len(clean(value)) <= 120:
                raise ValueError("Invalid transcribed value")
            value = clean(value)
            if rule_id != "R042":
                if not isinstance(unit,str) or not 0 < len(clean(unit)) <= 30:
                    raise ValueError("Invalid transcribed unit")
                unit = clean(unit)
                # When the transcription repeats the percent unit, keep the magnitude in percentage points.
                if field == "ratio" and unit == "%":
                    value = value.removesuffix("%").rstrip()
                number(value)
            elif unit is not None:
                raise ValueError("Dates and claims do not have a unit")
        else:
            if value is not None:
                raise ValueError("Unresolved observation cannot supply a value")
            if unit is not None and (
                    not isinstance(unit,str) or clean(unit) not in params.get("units",{})):
                raise ValueError("Invalid unit for unresolved observation")
            # A visible unit does not supply a measurement for an unresolved field.
            unit = None
        # A missing-field claim needs a reliably localized whole check region.
        if state == "missing" and box is None:
            state = "unreadable"
        title = LABELS[field] + (f"（{name}）" if field == "ratio" and name is not None else "")
        printed = original_value if field == "window_claim" else value
        fact = (f"{title}：{printed}" + (f" {unit}" if unit else "") if state == "readable"
                else f"完整检查范围未见{title}。" if state == "missing" else f"{title}不可确认。")
        proof = evidence(material,fact,box,rule["rule_text"])
        values[(field,name if field=="ratio" else None)].append((state,value,unit,proof))
    return values


def consensus(entries):
    """Build a single supported fact and keep the original citations for disagreements."""
    readable = {(val,unit) for status,val,unit,_ in entries if status=="readable"}
    statuses = {entry[0] for entry in entries}
    citations = [entry[3] for entry in entries]
    if len(readable)==1 and "missing" not in statuses:
        return next(iter(readable)),citations
    return None,citations


def review_family(raw, task, rule, trace):
    params=rule["numeric_policy"]
    rows=observations(raw,task,rule)
    trace["parameter_check"]={"policy":params,"facts":raw["parameter_facts"],"model_label":raw.get("label")}
    selected={key:consensus(entries) for key,entries in rows.items()}
    citations=[]
    for _,refs in selected.values():
        for ref in refs:
            if ref not in citations:
                citations.append(ref)
    if not citations:
        citations=unconfirmed_pages(task,rule)

    def finish(label, reason):
        return result_for(rule,label,reason,citations)

    rid=rule["rule_id"]
    if rid=="R042":
        claim,_=selected.get(("window_claim",None),(None,[]))
        entries=rows.get(("window_claim",None),[])
        checked={(e[3]["material_id"],e[3]["page_index"]) for e in entries}
        eligible=source_pages(task,{"package_photos","instruction_photos"})
        if entries and checked==eligible.keys() and all(e[0]=="missing" for e in entries):
            return result_for(rule,"pass","完整检查范围没有该练习期限声明。",citations,"unused","not_applicable") | {
                "reason_code":"rule_not_applicable"}
        if not claim or claim_body(claim[0]) != compact_claim(params["claim"]):
            return result_for(rule,"ambiguous","无法确认是否声明了本条规则所约定的期限。",citations,"claim_unknown","unknown")
        source,_=selected.get(("production_date",None),(None,[]))
        if not source or (production:=calendar(source[0])) is None:
            return finish("ambiguous","已见相关声明，生产日不清楚或不是合法公历日期。")
        end=window(production,params["calendar_days"])
        review=calendar(task["review_date"])
        if end is None or review is None:
            return finish("ambiguous","无法计算合法审核日期区间。")
        start_ok=review>=production if params["start_inclusive"] else review>production
        end_ok=review<=end if params["end_inclusive"] else review<end
        trace["parameter_check"]["computed"]={"production":str(production),"review":str(review),"end":str(end),
            "start_inclusive":params["start_inclusive"],"end_inclusive":params["end_inclusive"]}
        return finish("pass" if start_ok and end_ok else "reject",
            f"生产日 {production}，末日 {end}（{'含' if params['end_inclusive'] else '不含'}），审核日 {review}。")

    unsupported=[(key, pair[1]) for key,(pair,_) in selected.items() if pair and pair[1] not in params["units"]]
    if unsupported:
        return finish("reject",f"原图单位超出本规则允许范围：{'、'.join(unit for _,unit in unsupported)}。")
    vals={key:number(pair[0])*Fraction(params["units"][pair[1]])
          for key,(pair,_) in selected.items() if pair}
    trace["parameter_check"]["computed"]={":".join(filter(None,key)):str(value) for key,value in vals.items()}
    if rid=="R037":
        cap=vals.get(("capacity",None))
        declared=task["metadata"].get(params["declaration"])
        try:
            ref=number(declared)
        except ValueError:
            return finish("ambiguous","任务缺少可用的申报容量。")
        if cap is None:
            return finish("ambiguous","包装容量缺少唯一可核实的读数。")
        same=abs(cap-ref)<=params["tolerance"]
        return finish("pass" if same else "reject",f"包装容量换算为 {cap} mL，申报 {ref} mL。")
    if rid=="R038":
        net,gross=vals.get(("net",None)),vals.get(("gross",None))
        if any(v<params["minimum"] or (v==params["minimum"] and not params["minimum_inclusive"]) for v in vals.values()):
            return finish("reject","已核实的净重或总重不为正。")
        if net is None or gross is None:
            return finish("ambiguous","缺少可核实的净重或总重。")
        valid=net<=gross if params["equality_allowed"] else net<gross
        return finish("pass" if valid else "reject",f"净重 {net} g，总重 {gross} g。")
    if rid=="R039":
        try:
            target=number(task["metadata"].get(params["declaration"]))*params["units"][params["declaration_unit"]]
        except ValueError:
            return finish("ambiguous","任务缺少可用的申报高度。")
        low,high=vals.get(("lower",None)),vals.get(("upper",None))
        inclusive=params["endpoints_inclusive"]
        outside=(low is not None and (target<low or (not inclusive and target==low))) or (
                 high is not None and (target>high or (not inclusive and target==high)))
        if outside:
            return finish("reject",f"申报高度 {target} mm 超出已知端点。")
        if low is None or high is None:
            return finish("ambiguous","已知端点未证实越界，剩余端点不可确认。")
        return finish("pass",f"申报 {target} mm，包装区间 {low}–{high} mm。")
    if any(not params["minimum"]<=v<=params["maximum"] for v in vals.values()):
        return finish("reject","至少一项可核实百分比超出允许区间。")
    if len(rows)!=params["count"] or len(vals)!=params["count"]:
        return finish("ambiguous","无法确认三个不同填充物类别的百分比。")
    total=sum(vals.values())
    return finish("pass" if total==params["total"] else "reject",f"三项百分比精确合计 {total}%。")


def display_decimal(value):
    # Weight conversions and percentage limits have terminating decimal expansions.
    with localcontext() as context:
        context.prec = len(str(abs(value.numerator))) + 4 * len(str(value.denominator))
        return format(Decimal(value.numerator) / Decimal(value.denominator), "f")


def compare_face_weights(raw, task, rule, *, calculation=None, diagnostics=None):
    """Use exact arithmetic when both submitted package faces have one readable weight."""
    weights=raw.get("weights")
    if not isinstance(weights,list):
        raise ResponseFieldError("$.weights","expected_array")
    params=rule.get("numeric_policy") or compile_parameters(rule)
    materials=source_pages(task,{"package_photos"})
    context=task["metadata"].get("material_context",{})
    values,citations={},[]
    complete = len(weights) == len(materials) == len(params["faces"])
    for index,item in enumerate(weights):
        field=f"$.weights[{index}]"
        if not isinstance(item,dict):
            raise ResponseFieldError(field,"expected_object")
        for key in ("material_id","page_index","value","unit"):
            if key not in item:
                raise ResponseFieldError(f"{field}.{key}","required_field")
        if not isinstance(item["material_id"],str) or not any(m==item["material_id"] for m,_ in materials):
            raise ResponseFieldError(f"{field}.material_id","unknown_or_ineligible_source")
        if type(item["page_index"]) is not int or (item["material_id"],item["page_index"]) not in materials:
            raise ResponseFieldError(f"{field}.page_index","unknown_or_ineligible_source_page")
        material = materials[item["material_id"], item["page_index"]]
        face=context.get(material["material_id"],{}).get("face_id")
        if face not in params["faces"] or face in values:
            if diagnostics is not None:
                diagnostics.append(dict(field=field+".material_id",code="face_role_not_unique"))
            complete = False
            continue
        value,unit=item["value"],item["unit"]
        if not isinstance(value,str) or not isinstance(unit,str) or unit not in params["units"]:
            if diagnostics is not None:
                diagnostics.append(dict(field=field+(".value" if not isinstance(value,str) else ".unit"),
                                        code="unconfirmed_transcription_or_unit"))
            complete = False
            continue
        try:
            values[face]=number(value)*Fraction(params["units"][unit])
        except ValueError as exc:
            raise ResponseFieldError(f"{field}.value","invalid_decimal") from exc
        box = item.get("bbox")
        if box is not None and not bbox_ok(box):
            if diagnostics is not None:
                diagnostics.append(dict(field=field+".bbox", code="expected_normalized_xyxy",
                                        resolution="source_page_only",
                                        material_id=material["material_id"], page_index=material["page_index"]))
            box = None
        side="正面" if face=="front" else "背面"
        citations.append(evidence(material,f"{side}标称重量 {value} {unit}",box,rule["rule_text"]))
    if not complete:
        return None
    high,low=max(values.values()),min(values.values())
    difference=high-low
    measured=high if params["denominator"]=="larger" else low
    threshold=measured*params["tolerance_percent"]/100
    valid=difference<=threshold if params["endpoints_inclusive"] else difference<threshold
    rate=f'{params["tolerance_percent"]}%'
    included="（含边界）" if params["endpoints_inclusive"] else "（不含边界）"
    if low<=params["minimum"]:
        label,reason="reject","包装标称重量须均大于零。"
    elif not valid:
        label,reason="reject",f"正反面重量差超过较大值的 {rate} 允许范围。"
    else:
        label,reason="pass",f"正反面重量均大于零，差值在较大值的 {rate} 以内{included}。"
    if calculation is not None:
        comparison = ("nonpositive" if low<=params["minimum"] else
                      "below" if difference<threshold else "equal" if difference==threshold else "above")
        calculation.update(actual_g=display_decimal(difference),base_g=display_decimal(measured),
                           allowed_g=display_decimal(threshold),percent=params["tolerance_percent"],
                           comparison=comparison)
    return outcome(label,reason,citations,"weight_tolerance_"+label)
