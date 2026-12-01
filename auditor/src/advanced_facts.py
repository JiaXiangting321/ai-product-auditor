"""Deterministic advanced decisions on page-bound visual facts."""

from collections import defaultdict

from decisions import clean, evidence
from protocol.contracts import bbox_ok


SCHEMAS = {
    "R005": ("occlusion_pages", "逐张返回 {material_id,page_index,target,anchors}。target 为 {status,value,bbox}，"
             "status 为 readable（该字段无遮挡可读）、unreadable（目标位置可辨但内容不可读）、"
             "occluded（字段上有可见遮挡）、missing（目标区完整可见且没有字段）、unknown（检查范围不明确）。"
             "anchors 是同一实物标签的稳定标识，如材料编号，元素 {name,status,value,bbox}。"
             "保留未能读出的锚点；只用两页都可读的同名标识确认或排除同一字段。"),
    "R021": ("label_pages", "逐张返回 {material_id,page_index,bbox_unit,complete,bbox,labels}。每页必须声明 bbox_unit 为 pixels 或 normalized；该页检查区、标签及字段的所有 bbox 统一为 xyxy。像素以随图提供的原始宽高为准，归一化横坐标除以宽、纵坐标除以高，空框填 null。complete 表示本页标签检查范围完整。"
             "labels 逐个记录 {boundary,bbox,model,number}。boundary 取 clear 或 unclear，另填 boundary_obscured 布尔值；若遮挡边界导致无法确认归属，即使两个值都可读也填 unclear。"
             "model、number 为 {status,value,bbox}，status 取 readable、missing、unreadable 或 unknown。"
             "只将明显处于本标签内的字段归到该标签；缺失必须在完整可见范围内确认。"),
    "R035": ("text_pages", "逐张返回 {material_id,page_index,complete,bbox,lines}。"
             "complete 表示相关文案区域完整且没有遮挡；lines 逐条抄录独立可读的原文句子 {text,bbox}，"
             "不要补全未知文字，不要改大小写、内部空格或标点。bbox 定位各句原文，页 bbox 定位检查区域。"
             "两种框均为相对送入图片宽高的 0–1 归一化 xyxy，严禁返回像素坐标；不能可靠定位时填 null。"),
    "R060": ("model_pages", "逐张返回 {material_id,page_index,package,tag}。先分别定位盒体轮廓与附签轮廓，"
             "沿连接件确认附签；独立纸片上的字属于附签，包围整个场景的画布不是盒体边界。"
             "每个载体返回 {coverage,bbox,fields}。bbox 是该载体边框或完整检查区域的归一化 xyxy；"
             "coverage 为 complete（载体及全部印字完整清楚）、partial（有遮挡、裁切或字段名无法核实）、"
             "not_shown（本页未展示）、ruled_out（完整实物视图可确认该附签不存在）或 unknown。"
             "fields 逐项抄录载体内字段 {name,value,bbox}，包括批次和编号，字段名或值看不清填 null。"
             "字段框只覆盖对应行。载体归属无法判明用 unknown。单页未展示附签时用 not_shown、fields 为空、bbox 填 null。使用 ruled_out 须给出支持排除的完整检查范围。"
             "不要把其他字段改名为型号，保留未定义的尺寸条件。"),
}
AMBIGUOUS = {"unreadable", "unknown", "occluded"}


def utf_text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise ValueError("Expected visible text")
    return value.strip()


def region(row):
    bounds = row.get("bbox")
    if bounds is not None and not bbox_ok(bounds):
        raise ValueError("Invalid visual fact box")
    return bounds


def field(row, allowed):
    state = row["status"]
    if state not in allowed:
        raise ValueError("Unknown visual field status")
    value = utf_text(row["value"]) if state == "readable" else None
    return state, value, region(row)


def page_facts(raw, task, key, roles=("package_photos", "tag_photos")):
    rows = raw[key]
    if not isinstance(rows, list) or len(rows) > len(task["materials"]):
        raise ValueError("Expected bounded per-page facts")
    materials = {(m["material_id"], m["page_index"]): m for m in task["materials"]}
    checked = {}
    for row in rows:
        ref = row["material_id"], row["page_index"]
        if type(ref[1]) is not int or ref not in materials or ref in checked:
            raise ValueError("Unknown or duplicate fact source page")
        if materials[ref]["role"] not in roles:
            raise ValueError("This fact requires a photographed package or tag page")
        checked[ref] = row
    return [(materials[ref], checked.get(ref)) for ref in sorted(materials)
            if materials[ref]["role"] in roles]


def complete(row):
    if type(row["complete"]) is not bool:
        raise ValueError("Expected a coverage boolean")
    return row["complete"]


def bounded_list(value):
    if not isinstance(value, list) or len(value) > 80:
        raise ValueError("Expected a bounded visual fact list")
    return value


def outcome(label, code, reason, citations, applicability="applicable"):
    unique = []
    for citation in citations:
        if citation not in unique:
            unique.append(citation)
    return dict(label=label, applicability=applicability, reason_code=code, reason=reason,
                evidence=unique)


def anchor_caption(name, value):
    return f"{name}为{value}。" if value is not None else f"{name}无法比较。"


def compare_occlusion(raw, task, quote):
    name = clean(task["metadata"].get("target_field"))
    if not name:
        return outcome("ambiguous", "r005_target_unknown", "未能确认申报要求核验的字段。", [], "unknown")
    views = []
    for material, row in page_facts(raw, task, "occlusion_pages"):
        statuses = {"readable", "missing", "occluded", "unreadable", "unknown"}
        state, value, box = field(row["target"], statuses) if row else ("unknown", None, None)
        message = {"readable": f"{name}可读，值为{value}。", "missing": f"完整可见区域没有{name}。",
                   "occluded": f"{name}有可见遮挡。", "unreadable": f"{name}不可读。",
                   "unknown": f"未能确认{name}所在区域。"}[state]
        proof = evidence(material, message, box, quote)
        anchors = {}
        if row:
            for anchor in bounded_list(row["anchors"]):
                anchor_name = clean(utf_text(anchor["name"]))
                if anchor_name == name or anchor_name in anchors:
                    raise ValueError("Compare distinct identity anchors, excluding the target")
                anchor_state, anchor_value, anchor_box = field(anchor, statuses)
                caption = anchor_caption(anchor_name, anchor_value)
                anchors[anchor_name] = (clean(anchor_value) if anchor_state == "readable" else None,
                                        evidence(material, caption, anchor_box, quote))
        views.append((state, proof, anchors))

    hidden = [(proof, anchors) for state, proof, anchors in views if state == "occluded"]
    clear = [(proof, anchors) for state, proof, anchors in views if state == "readable"]
    unresolved = [proof for state, proof, _ in views if state in ("unknown", "unreadable")]
    if not hidden:
        if clear and not unresolved:
            return outcome("pass", "r005_visible", "可查视图中，目标字段无遮挡可读。", [p for p, _ in clear])
        return outcome("ambiguous", "r005_visibility_unknown", "无法确认目标字段是否被遮挡。", unresolved or [p for _, p, _ in views])

    conclusions = []
    for hidden_proof, hidden_anchors in hidden:
        matched, different, unverified = [], [], []
        for clear_proof, clear_anchors in clear:
            shared = [key for key in sorted(hidden_anchors.keys() & clear_anchors.keys())
                      if hidden_anchors[key][0] is not None and clear_anchors[key][0] is not None]
            paired = [proof for key in shared for proof in (hidden_anchors[key][1], clear_anchors[key][1])]
            if any(hidden_anchors[key][0] != clear_anchors[key][0] for key in shared):
                different.extend([clear_proof, *paired])
            elif shared:
                matched.extend([clear_proof, *paired])
            else:
                weak_anchors = [proof for key in sorted(hidden_anchors.keys() & clear_anchors.keys())
                                for proof in (hidden_anchors[key][1], clear_anchors[key][1])]
                unverified.extend([clear_proof, *weak_anchors])
        if matched:
            conclusions.append(("pass", "r005_same_identity", [hidden_proof, *matched]))
        elif unverified or unresolved:
            conclusions.append(("ambiguous", "r005_identity_unknown", [hidden_proof, *unverified, *unresolved]))
        else:
            code = "r005_different_identity" if different else "r005_supplement_missing"
            conclusions.append(("reject", code, [hidden_proof, *different]))
    priority = {"reject": 0, "ambiguous": 1, "pass": 2}
    label, code, _ = min(conclusions, key=lambda fact: priority[fact[0]])
    messages = {
        "r005_same_identity": "两图均可读的同名标识一致，补图显示同一字段且无遮挡。",
        "r005_different_identity": "两图均可读的同名标识明确不同，所见补图属于不同标签。",
        "r005_identity_unknown": "可疑补图的同一字段身份或可读性无法确认。",
        "r005_supplement_missing": "目标字段有可见遮挡，未见可读的补图。",
    }
    citations = []
    for state, _code, proofs in conclusions:
        if state == label:
            citations.extend(proof for proof in proofs if proof not in citations)
    return outcome(label, code, messages[code], citations)


def compare_labels(raw, task, quote):
    passed, missing, uncertain = [], [], []
    split = set()
    for material, row in page_facts(raw, task, "label_pages"):
        if not row or not complete(row):
            uncertain.append(evidence(material, "标签检查范围不完整。", region(row) if row else None, quote))
        for label in bounded_list(row["labels"]) if row else []:
            if label["boundary"] not in ("clear", "unclear"):
                raise ValueError("Unknown label boundary")
            readings = [field(label[k], {"readable", "missing", "unreadable", "unknown"}) for k in ("model", "number")]
            status = {state for state, _, _ in readings}
            parts = [f"{name}为{value}" if value is not None else f"{name}" +
                     {"missing": "缺失", "unreadable": "不可读", "unknown": "无法确认"}[state]
                     for name, (state, value, _) in zip(("型号", "材料编号"), readings)]
            if label["boundary"] == "unclear":
                uncertain.append(evidence(material, "标签边界不可确认，" + "，".join(parts), region(label), quote))
            elif status == {"readable"}:
                passed.append(evidence(material, "同一清晰边界内，" + "，".join(parts), region(label), quote))
            elif status & AMBIGUOUS:
                uncertain.append(evidence(material, "同签字段待核，" + "，".join(parts), region(label), quote))
            else:
                split.update(i for i, (state, _, _) in enumerate(readings) if state == "readable")
                missing.append(evidence(material, "清晰标签内，" + "，".join(parts), region(label), quote))
        if row and row["complete"] and not row["labels"]:
            missing.append(evidence(material, "完整检查范围内未见可辨标签。", region(row), quote))
    if passed:
        return outcome("pass", "r021_same_label", "型号和材料编号位于同一张边界可辨的标签。", passed)
    if uncertain or not missing:
        return outcome("ambiguous", "r021_label_unknown", "字段可读性或标签边界不足以确认同签。", uncertain)
    message = "型号和材料编号分散在不同标签，未见同签。" if len(split) == 2 else "完整可见的标签内缺少所需字段，未见同签。"
    return outcome("reject", "r021_label_fields_missing", message, missing)


def compare_text(raw, task, quote):
    requirements = {"中文": ("保持干燥",), "英文": ("Keep dry",), "双语": ("保持干燥", "Keep dry")}
    required = requirements.get(clean(task["metadata"].get("language_mode")))
    if required is None:
        return outcome("ambiguous", "r035_language_unknown", "申报语言模式无法确认。", [], "unknown")
    available, readable, unclear = {}, [], []
    for material, row in page_facts(raw, task, "text_pages"):
        bounds = row.get("bbox") if row else None
        bad_coverage_box = bounds is not None and not bbox_ok(bounds)
        if not row or not complete(row):
            unclear.append(evidence(material, "文案检查范围不完整或不可读。", None if bad_coverage_box else bounds, quote))
        elif bad_coverage_box:
            unclear.append(evidence(material, "文案检查范围的坐标无效，无法定位完整范围。", None, quote))
        else:
            readable.append(evidence(material, "完整可读的文案检查范围。", bounds, quote))
        for line in bounded_list(row["lines"]) if row else []:
            text = utf_text(line["text"])
            line_box = line.get("bbox")
            proof = evidence(material, f"可读原文“{text}”。", line_box if bbox_ok(line_box) else None, quote)
            if text in required:
                available.setdefault(text, proof)
            elif text.lower() == "keep dry" and "Keep dry" in required:
                readable.append(proof)
    missing = [line for line in required if line not in available]
    if not missing:
        return outcome("pass", "r035_required_text", "申报语言要求的完整文案均可见。", [available[line] for line in required])
    caption = "、".join(f"“{line}”" for line in missing)
    if unclear or not readable:
        return outcome("ambiguous", "r035_text_unknown", f"未能确认是否显示{caption}。", unclear)
    return outcome("reject", "r035_required_text_missing", f"完整文案范围内未见精确原文{caption}。", readable)


def scan_location(scan, kind):
    coverage = scan["coverage"]
    if coverage not in ("complete", "partial", "unknown", "not_shown", "ruled_out"):
        raise ValueError("Unknown carrier coverage")
    bounds = region(scan)
    lines = bounded_list(scan["fields"])
    if coverage == "not_shown":
        if lines or bounds:
            raise ValueError("Unshown carrier contains visible data")
        return "not_shown", None, None
    if coverage == "ruled_out":
        if kind != "tag" or lines or not bounds:
            raise ValueError("Ruling out a tag requires an inspected area")
        return "missing", None, bounds
    if not bounds or coverage == "unknown":
        return "unknown", None, None
    values = set()
    unclear = False
    for line in lines:
        box = region(line)
        if not box or not (bounds[0] <= box[0] < box[2] <= bounds[2]
                           and bounds[1] <= box[1] < box[3] <= bounds[3]):
            return "unknown", None, None
        if line["name"] is None:
            unclear = True
        elif clean(utf_text(line["name"])).rstrip(":").strip() == "型号":
            if line["value"] is None:
                unclear = True
            else:
                values.add(utf_text(line["value"]))
    if len(values) == 1 and not unclear:
        # Keep carrier context. A tag reading also needs the connector visible.
        return "readable", values.pop(), bounds if kind == "package" else None
    if coverage == "complete" and not values and not unclear:
        return "missing", None, bounds
    return "unknown", None, bounds


def compare_model_locations(raw, task, quote):
    locations = {"package": defaultdict(list), "tag": defaultdict(list)}
    labels = {"package": "外包装", "tag": "附签"}
    for material, row in page_facts(raw, task, "model_pages"):
        for kind, states in locations.items():
            location = labels[kind]
            if row and "coverage" in row[kind]:
                state, value, box = scan_location(row[kind], kind)
            elif row:
                state, value, box = field(row[kind], {"readable", "missing", "unreadable", "unknown", "not_shown"})
                if state == "readable":
                    name = clean(utf_text(row[kind]["field_name"])).rstrip(":").strip()
                    if name != "型号":
                        states["unknown"].append(evidence(material, f"{location}框内是“{name}”字段，型号仍无法确认。",
                                                      box, quote))
                        continue
            else:
                state, value, box = "unknown", None, None
            fact = {"readable": f"{location}的型号字段为{value}。", "missing": f"{location}完整可查，未见型号字段。",
                    "unreadable": f"{location}的型号字段不可读。", "unknown": f"{location}的型号检查范围无法确认。",
                    "not_shown": f"本页未展示{location}。"}[state]
            if kind == "tag" and state == "unknown":
                # An unidentified tag's text box cannot show its relation to the package.
                box = None
            states[state].append(evidence(material, fact, box, quote))
    package, tag = locations["package"], locations["tag"]
    if package["readable"]:
        return outcome("pass", "r060_model_on_package", "外包装明确显示型号，尺寸两种情形均允许。", package["readable"])
    if tag["readable"]:
        return outcome("ambiguous", "r060_size_threshold_unknown",
                       "已看到附签型号，无法从外包装确认型号；是否允许依赖未定义的尺寸条件。",
                       tag["readable"] + package["missing"] + package["unreadable"] + package["unknown"])
    unclear = package["unreadable"] + package["unknown"] + tag["unreadable"] + tag["unknown"]
    if not unclear and package["missing"] and tag["missing"]:
        return outcome("reject", "r060_model_missing_both", "外包装和附签均完整可查，并且均未见型号。", package["missing"] + tag["missing"])
    return outcome("ambiguous", "r060_model_location_unknown", "至少一处型号或检查范围未能确认。",
                   unclear or package["not_shown"] + tag["not_shown"])


CHECKS = {"R005": compare_occlusion, "R021": compare_labels, "R035": compare_text, "R060": compare_model_locations}
