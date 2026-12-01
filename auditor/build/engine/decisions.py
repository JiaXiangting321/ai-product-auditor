"""Deterministic decisions over observations. No image, network, or reference access."""
from collections import defaultdict
from datetime import date
import re
import unicodedata


B001_FIELDS = {
    "label": ("model", "number"),
    "certificate": ("number", "models", "start", "end"),
}
NAMES = {"model": "型号", "number": "材料编号", "models": "覆盖型号",
         "start": "有效起始日", "end": "有效截止日"}
SERIAL = re.compile(r"QLAB-[0-9]{6}")
LATIN = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz", " -")
UNKNOWN = ("partial", "unclear")


def clean(value):
    return unicodedata.normalize("NFKC", value).strip() if isinstance(value, str) else ""


def model(value):
    return clean(value).translate(LATIN)


def calendar(value):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", clean(value)):
        try:
            return date.fromisoformat(clean(value))
        except ValueError:
            pass
    return None


def applicability(task, policy):
    conditions = policy.get("applicability", {})
    metadata = task["metadata"]
    if any(clean(metadata.get(k)) and clean(metadata[k]) != value
           for k, value in conditions.items()):
        return "not_applicable", "rule_not_applicable", "申报条件明确不满足适用范围。"
    missing = [k for k in conditions if not clean(metadata.get(k))]
    if missing:
        return "unknown", "applicability_unknown", "缺少适用性申报条件 " + "、".join(missing) + "。"
    return "applicable", "", ""


def expected_materials(task, policy):
    roles = policy["material_roles"]
    return [m for m in task["materials"] if m["role"] in roles]


def evidence(material, fact, bbox, quote):
    result = {"material_id": material["material_id"], "page_index": material["page_index"],
              "fact": fact, "rule_quote": quote}
    if bbox is not None:
        result["bbox"] = bbox
    else:
        result["fact"] += "（仅能定位至源页）"
    return result


def finding(label, code, reason, *items):
    return {"label": label, "code": code, "reason": reason, "evidence": list(items)}


def assemble(findings, fallback):
    priority = {"conflict": 0, "reject": 1, "ambiguous": 2, "pass": 3}
    findings = sorted(findings, key=lambda item: priority[item["label"]])
    first = findings[0]
    entries = []
    for item in findings:
        if not item["evidence"] and fallback:
            item["evidence"] = fallback
        for entry in item["evidence"]:
            if entry not in entries:
                entries.append(entry)
    reasons = [item["reason"].removesuffix("。") for item in findings
               if item["label"] == first["label"] and item["code"] not in ("observation", "validity_observed")]
    return {
        "label": "ambiguous" if first["label"] == "conflict" else first["label"],
        "applicability": "applicable", "reason_code": first["code"],
        "reason": "；".join(dict.fromkeys(reasons or [first["reason"].removesuffix("。")]))[:16000] + "。",
        "evidence": entries[:1000], "findings": findings,
    }


def field_value(field):
    return clean(field["value"]) if field["status"] == "readable" else ""


def b001_entries(pages, policy):
    for material, page in pages:
        for obj in page["objects"]:
            kind = obj["kind"]
            fields = obj["fields"]
            quote = policy["clauses"]["certificate" if kind == "certificate" else "label"]
            active = {"active": "未见作废标记", "void": "标注作废", "unknown": "作废状态不可确认"}
            fact = ("证明文件" if kind == "certificate" else
                    {"package": "外包装标签", "tag": "附签", "other": "其他载体标签",
                     "unknown": "载体不可确认的标签"}[obj["carrier"]])
            status_box = obj.get("validity_bbox") if obj["validity"] != "active" else None
            region = evidence(material, f"{fact}，{active[obj['validity']]}",
                              status_box or obj["bbox"], policy["clauses"]["conflict"])
            parts = {}
            for key, field in fields.items():
                statement = field["line"] or field_value(field)
                if field["status"] == "missing":
                    statement = "在完整检查范围内未见" + NAMES[key]
                elif field["status"] == "unreadable":
                    statement = NAMES[key] + "不可读或无法确认"
                rule_quote = policy["clauses"]["date"] if key in ("start", "end") else quote
                parts[key] = evidence(material, statement, field["bbox"], rule_quote)
            if kind == "label":
                connection = {"attached": "可见附签与包装连接", "detached": "可见附签没有固定在包装上",
                              "unknown": "附签与包装的连接关系无法确认"}
                parts["carrier"] = evidence(
                    material, fact + ("，" + connection[obj["connection"]] if obj["carrier"] == "tag" else ""),
                    obj.get("connection_bbox") or obj["bbox"], policy["clauses"]["carrier"])
            yield {"object": obj, "fields": fields, "region": region, "parts": parts, "material": material}


def b001_packaging_label_numbers(labels):
    by_number = defaultdict(list)
    for entry in labels:
        obj = entry["object"]
        if obj["carrier"] != "package" and not (obj["carrier"] == "tag" and obj["connection"] == "attached"):
            continue
        number = field_value(entry["fields"]["number"])
        if number:
            by_number[number].append(entry)
    return by_number


def b001_date_differences(documents):
    differing_fields = []
    citations = []
    for endpoint in ("start", "end"):
        visible = [(value, entry) for entry in documents
                   if (value := field_value(entry["fields"][endpoint]))]
        if len({value for value, _ in visible}) <= 1:
            continue
        differing_fields.append(NAMES[endpoint])
        for _, entry in visible:
            citations.extend((entry["parts"]["number"], entry["parts"][endpoint]))
            if entry["object"]["validity"] == "unknown":
                citations.append(entry["region"])
    return "、".join(differing_fields), citations


def b001_certificate_conflicts(proofs):
    by_number = defaultdict(list)
    for entry in proofs:
        number = field_value(entry["fields"]["number"])
        if number:
            by_number[number].append(entry)
    for number, documents in by_number.items():
        active = [entry for entry in documents if entry["object"]["validity"] == "active"]
        fields, citations = b001_date_differences(active)
        if fields:
            yield finding("conflict", "certificate_period_conflict",
                          f"编号 {number} 的未作废证明显示不同的{fields}。", *citations)
            continue
        if len(active) < len(documents):
            fields, citations = b001_date_differences(documents)
            if fields:
                yield finding("ambiguous", "certificate_conflict_validity_unknown",
                              f"编号 {number} 的证明显示不同的{fields}，"
                              "其中有证明的作废状态无法确认，可能存在有效期冲突。", *citations)


def b001_conflicts(labels, proofs, unknown_labels):
    conflicts = []
    by_number = b001_packaging_label_numbers(labels)
    if len(by_number) > 1:
        conflicts.append(finding("conflict", "label_number_conflict",
                                 "同一包装的未作废标签显示不同的材料编号。",
                                 *(entry["parts"]["number"] for group in by_number.values() for entry in group)))
    conflicts.extend(b001_certificate_conflicts(proofs))
    if not by_number or any(item["label"] == "conflict" for item in conflicts):
        return conflicts
    active_number, active_labels = next(iter(by_number.items()))
    for number, entries in b001_packaging_label_numbers(unknown_labels).items():
        if number != active_number:
            conflicts.append(finding(
                "ambiguous", "label_conflict_validity_unknown",
                f"同一包装的标签编号 {active_number} 与 {number} 不同，后者作废状态无法确认，可能存在编号冲突。",
                *(entry["parts"]["number"] for entry in active_labels),
                *(item for entry in entries for item in (entry["parts"]["number"], entry["region"])),
            ))
    return conflicts


def check_b001_object(entry, task, policy):
    """Each admissible object is checked independently, so fields cannot be spliced."""
    obj, fields, parts = (entry[k] for k in ("object", "fields", "parts"))
    metadata = task["metadata"]
    declared = model(metadata.get("declared_model"))
    problems = []
    for key, field in fields.items():
        if field["status"] != "readable":
            missing = field["status"] == "missing"
            problems.append(finding("reject" if missing else "ambiguous",
                                    "field_missing" if missing else "field_unreadable",
                                    parts[key]["fact"], parts[key]))
    number = field_value(fields["number"])
    if number and not SERIAL.fullmatch(number):
        problems.append(finding("reject", "invalid_material_number",
                                f"材料编号 {number} 不符合 QLAB- 加六位数字格式。", parts["number"]))
    if obj["kind"] == "label":
        carrier = obj["carrier"]
        source = metadata.get("material_context")
        context = source.get(entry["material"]["material_id"]) if isinstance(source, dict) else {}
        source_type = context.get("source_type") if isinstance(context, dict) else None
        limit = policy["small_package_mm"]
        size = metadata.get("package_longest_edge_mm")
        if carrier == "other" or source_type in ("design", "render"):
            problems.append(finding("reject", "invalid_package_carrier", "该标签的载体或来源不符合包装实拍要求。", parts["carrier"]))
        elif carrier == "unknown":
            problems.append(finding("ambiguous", "package_carrier_unknown", "标签所在载体无法确认。", parts["carrier"]))
        elif carrier == "tag":
            if type(size) not in (int, float) or not 0 < size < float("inf"):
                problems.append(finding("ambiguous", "package_size_unknown", "附签例外所需的申报包装尺寸缺失或无效。", parts["carrier"]))
            elif size >= limit:
                problems.append(finding("reject", "tag_above_size_limit",
                                        f"申报最长边 {size} mm 达到 {limit} mm 阈值，字段须位于外包装。", parts["carrier"]))
            if obj["connection"] != "attached":
                detached = obj["connection"] == "detached"
                problems.append(finding("reject" if detached else "ambiguous", "tag_connection",
                                        parts["carrier"]["fact"], parts["carrier"]))
        if value := field_value(fields["model"]):
            if declared and model(value) != declared:
                problems.append(finding("reject", "label_model_mismatch",
                                        f"包装型号 {value} 与申报 {metadata['declared_model']} 不一致。", parts["model"]))
    else:
        if value := field_value(fields["models"]):
            covered = re.split(r"[、,;/\n]+", value)
            if declared and not any(model(candidate) == declared and not re.search(r"[*?]", candidate)
                                    for candidate in covered):
                problems.append(finding("reject", "certificate_model_mismatch",
                                        f"覆盖型号 {value} 未列出申报型号 {metadata['declared_model']}。", parts["models"]))
        start, end = (calendar(field_value(fields[key])) for key in ("start", "end"))
        for key, parsed in (("start", start), ("end", end)):
            if field_value(fields[key]) and parsed is None:
                problems.append(finding("reject", "invalid_date", f"{NAMES[key]}不是合法公历日期。", parts[key]))
        review = calendar(task["review_date"])
        if ((start and end and start > end) or
                (review and ((start and review < start) or (end and review > end)))):
            problems.append(finding("reject", "date_out_of_range", "有效期顺序错误或审核基准日超出有效期。",
                                    parts["start"], parts["end"]))
    return problems


def b001(task, pages, policy, fallback):
    all_entries = list(b001_entries(pages, policy))
    groups = defaultdict(list)
    unknown_groups = defaultdict(list)
    findings = []
    for entry in all_entries:
        obj = entry["object"]
        if obj["validity"] == "active":
            groups[obj["kind"]].append(entry)
        elif obj["validity"] == "unknown":
            unknown_groups[obj["kind"]].append(entry)
    labels, proofs = groups["label"], groups["certificate"]
    conflicts = b001_conflicts(labels, proofs + unknown_groups["certificate"], unknown_groups["label"])
    if any(item["label"] == "conflict" for item in conflicts):
        return assemble(conflicts, fallback)
    findings.extend(conflicts)
    if not model(task["metadata"].get("declared_model")):
        findings.append(finding("ambiguous", "declared_model_unknown", "申报型号缺失或无法确认。"))
    if calendar(task["review_date"]) is None:
        findings.append(finding("ambiguous", "review_date_unknown", "审核基准日期无效。"))
    candidates = {}
    for kind in B001_FIELDS:
        roles = ("package_photos", "tag_photos") if kind == "label" else ("certificate_pages",)
        relevant = [(m, page) for m, page in pages if m["role"] in roles]
        unknown = bool(unknown_groups[kind]) or any(page["coverage"] in UNKNOWN for _, page in relevant)
        checked = [(entry, check_b001_object(entry, task, policy)) for entry in groups[kind]]
        candidates[kind] = [(entry, problems) for entry, problems in checked
                            if not any(x["label"] == "reject" for x in problems)]
        if not checked:
            name = "包装或附签的有效同签字段" if kind == "label" else "有效证明文件"
            findings.append(finding("ambiguous" if unknown else "reject", "required_material",
                                    f"无法确认{name}。" if unknown else f"未见{name}。",
                                    *(entry["region"] for entry in all_entries
                                      if entry["object"]["kind"] == kind)))
        elif not candidates[kind]:
            findings.extend(x for _, problems in checked for x in problems if x["label"] == "reject")
        elif kind == "label":
            for _, problems in checked:
                findings.extend(x for x in problems if x["code"] == "label_model_mismatch")
    proposed = []
    for label, label_problems in candidates["label"]:
        for proof, proof_problems in candidates["certificate"]:
            left, right = (field_value(item["fields"]["number"]) for item in (label, proof))
            if not left or not right or left == right:
                proposed.append((label_problems + proof_problems, label, proof))
    if not proposed and candidates["label"] and candidates["certificate"]:
        offered = [entry["parts"]["number"] for kind in candidates for entry, _ in candidates[kind]]
        findings.append(finding("reject", "cross_material_number_mismatch",
                                "包装标签与证明文件没有一致的材料编号。", *offered))
    elif proposed:
        problems, label, proof = min(proposed, key=lambda pair: len(pair[0]))
        findings.extend(problems)
        for entry in (label, proof):
            if any(x["label"] == "ambiguous" for x in problems):
                continue
            findings.append(finding("pass", "requirements_met", "包装同签字段、证明及有效期满足要求。",
                                    entry["region"], *entry["parts"].values()))
    for entry in all_entries:
        if entry["object"]["validity"] != "active":
            findings.append(finding("pass", "validity_observed", "已记录材料上的作废状态。",
                                    entry["region"]))
        else:
            findings.append(finding("pass", "observation", "已核验可见标签或证明字段。",
                                    entry["region"], *entry["parts"].values()))
    return assemble(findings, fallback)


def declared_components(metadata):
    rows = metadata.get("declared_components")
    if not isinstance(rows, list) or not rows:
        return None
    if any(not isinstance(row, dict) or not clean(row.get("component_id")) or not model(row.get("model"))
           for row in rows):
        return None
    pairs = {(clean(row["component_id"]), model(row["model"])) for row in rows}
    if len({component for component, _ in pairs}) != len(rows):
        return None
    return pairs


def r050(task, pages, policy, fallback):
    expected = declared_components(task["metadata"])
    if expected is None:
        return assemble([finding("ambiguous", "components_unknown", "申报组件与型号清单缺失或格式无法确认。")], fallback)
    quote = policy["clauses"]["pairs"]
    found = defaultdict(list)
    possible = []
    checked = defaultdict(list)
    complete_lists = []
    unknown_range = False
    table_count = 0
    for material, page in pages:
        unknown_range |= page["coverage"] in UNKNOWN
        for table in page["tables"]:
            table_count += 1
            unknown_range |= table["coverage"] in UNKNOWN
            if table["kind"] == "list" and table["coverage"] == "complete" and table.get("bbox"):
                complete_lists.append(evidence(material, "完整组件列表的检查范围", table["bbox"], quote))
            for pair in table_pairs(table):
                component, printed, status, box = pair
                key = (clean(component) or None, model(printed) or None)
                caption = f"组件 {component or '不可读'} × 型号 {printed or '不可读'}"
                state = {"present": "有记录", "absent": "无记录", "unreadable": "不可读"}[status]
                proof = evidence(material, f"{caption}，{state}", box, quote)
                if status == "present" and all(key):
                    found[key].append(proof)
                elif status == "absent" and all(key):
                    checked[key].append(proof)
                elif status != "absent":
                    possible.append((key, proof, status))
    failures = []
    for key, proofs in found.items():
        if key not in expected:
            failures.append(finding("reject", "unexpected_component_pair",
                                    f"组件表存在申报中没有的配对 {key[0]} × {key[1]}。", *proofs))
    for (component, model_name), proof, status in possible:
        compatible = any((component is None or a == component) and (model_name is None or b == model_name)
                         for a, b in expected)
        if status == "present" and not compatible:
            failures.append(finding("reject", "unexpected_component_anchor",
                                    "有记录的行或列标题已经与申报清单不符。", proof))
    if not table_count and not unknown_range:
        failures.append(finding("reject", "component_table_missing", "未见证明文件组件表。"))
    uncertain = []
    for a, b in sorted(expected - found.keys()):
        competing = [proof for (component, model_name), proof, _ in possible
                     if component in (None, a) and model_name in (None, b)]
        if competing or unknown_range:
            uncertain.append(finding("ambiguous", "component_pair_unreadable",
                                     f"申报配对 {a} × {b} 无法确认。", *competing))
        elif table_count:
            failures.append(finding("reject", "component_pair_missing",
                                    f"组件表缺少申报配对 {a} × {b}。", *(checked[(a, b)] or complete_lists)))
    possible_extra = [proof for (component, model_name), proof, _ in possible
                      if (component, model_name) not in expected]
    if not uncertain and (possible_extra or unknown_range):
        uncertain.append(finding("ambiguous", "component_table_unreadable",
                                 "组件表部分记录无法核实，可能存在额外配对。",
                                 *possible_extra))
    matches = [finding("pass", "pairs_match", "已核实申报组件与型号配对。", *proofs)
               for key, proofs in found.items() if key in expected]
    return assemble(failures + uncertain + matches, fallback)


def table_pairs(table):
    if table["kind"] == "matrix":
        for row, cells in zip(table["rows"], table["cells"]):
            for column, cell in zip(table["columns"], cells):
                yield row["value"], column["value"], cell["status"], cell["bbox"]
    else:
        for row in table["records"]:
            yield row["component"]["value"], row["model"]["value"], row["status"], row["bbox"]


def decide(task, pages, policy):
    applies, code, reason = applicability(task, policy)
    if applies != "applicable":
        label = "pass" if applies == "not_applicable" else "ambiguous"
        return {"label": label, "applicability": applies, "reason_code": code, "reason": reason,
                "evidence": [], "findings": [finding(label, code, reason)]}
    quote = policy["rule_text"]
    fallback = [
        evidence(material,
                 {"complete": "已检查该页的目标区域", "partial": "目标区域展示不完整",
                  "unclear": "该页的目标区域无法辨认", "irrelevant": "该页未显示与本规则相关的对象"}
                 [page["coverage"]], page["region"], quote)
        for material, page in pages
    ]
    if not fallback and task["materials"]:
        fallback = [evidence(task["materials"][0], "该页申报的材料角色不属于本条要求的检查范围", None, quote)]
    engine = b001 if policy["rule_id"] == "B001" else r050
    return engine(task, pages, policy, fallback)
