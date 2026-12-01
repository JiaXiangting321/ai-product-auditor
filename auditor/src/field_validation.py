"""Validate independent observations before R021/R060 decision and annotation."""
from advanced_facts import bounded_list, page_facts
from protocol.contracts import bbox_ok
from decisions import clean


def inside(box, bounds):
    return (bounds[0] <= box[0] < box[2] <= bounds[2]
            and bounds[1] <= box[1] < box[3] <= bounds[3])


def text_value(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 1000


def reading(raw, path, note, *, bounds=None, legacy=False):
    unknown = {"status": "unknown", "value": None, "bbox": None}
    states = ("readable", "missing", "unreadable", "unknown", "not_shown") if legacy else (
        "readable", "missing", "unreadable", "unknown")
    if not isinstance(raw, dict) or raw.get("status") not in states:
        note(path, "missing_or_invalid_observation")
        return unknown
    box = raw.get("bbox")
    if box is not None and (not bbox_ok(box) or (bounds and not inside(box, bounds))):
        note(path + ".bbox", "invalid_field_location")
        return unknown
    if raw["status"] == "readable":
        if not text_value(raw.get("value")) or (legacy and not text_value(raw.get("field_name"))):
            note(path, "readable_without_transcription")
            return unknown
    elif raw.get("value") is not None:
        note(path, "status_value_conflict")
        return unknown
    return raw


def label_page(row, note):
    result = dict(row)
    if type(row.get("complete")) is not bool:
        note("complete", "unconfirmed_coverage")
        result["complete"] = False
    if row.get("bbox") is not None and not bbox_ok(row["bbox"]):
        note("bbox", "invalid_inspection_region")
        result.update(bbox=None, complete=False)
    if not isinstance(row.get("labels"), list):
        note("labels", "unknown_label_inventory")
        result.update(labels=[], complete=False)
        return result
    if result["complete"] and not row["labels"] and not bbox_ok(row.get("bbox")):
        note("bbox", "empty_inventory_without_inspection_region")
        result["complete"] = False
    result["labels"] = []
    for index, raw in enumerate(bounded_list(row["labels"])):
        label = dict(raw) if isinstance(raw, dict) else {}
        path = f"labels[{index}]"
        bounds = label.get("bbox")
        if not bbox_ok(bounds):
            bounds = label["bbox"] = None
        if (not bounds or label.get("boundary") not in ("clear", "unclear")
                or label.get("boundary_obscured", False) is not False):
            note(path + ".boundary", "unverified_label_boundary")
            label["boundary"] = "unclear"
        for key in ("number", "model"):
            label[key] = reading(label.get(key), path+"."+key, note, bounds=bounds)
        result["labels"].append(label)
    return result


def carrier(raw, kind, note):
    unknown = {"coverage": "unknown", "bbox": None, "fields": []}
    if isinstance(raw, dict) and "coverage" not in raw and "status" in raw:
        return reading(raw, kind, note, legacy=True)
    if not isinstance(raw, dict) or raw.get("coverage") not in (
            "complete", "partial", "unknown", "not_shown", "ruled_out"):
        note(kind, "unknown_carrier_coverage")
        return unknown
    coverage, bounds, lines = raw["coverage"], raw.get("bbox"), raw.get("fields")
    if not isinstance(lines, list) or (bounds is not None and not bbox_ok(bounds)):
        note(kind, "invalid_carrier_inventory")
        return unknown
    lines = bounded_list(lines)
    if coverage == "ruled_out" and (kind != "tag" or not bounds or lines):
        note(kind, "unsupported_carrier_exclusion")
        return unknown
    if coverage == "not_shown" and (lines or bounds):
        note(kind, "unshown_carrier_has_observations")
        return unknown
    if coverage not in ("complete", "partial"):
        return raw
    if not bounds:
        note(kind+".bbox", "missing_carrier_extent")
        return unknown
    kept = []
    for index, line in enumerate(lines):
        path = f"{kind}.fields[{index}]"
        if (not isinstance(line, dict) or not bbox_ok(line.get("bbox"))
                or not inside(line["bbox"], bounds) or "name" not in line or "value" not in line
                or any(line[k] is not None and not text_value(line[k]) for k in ("name", "value"))):
            note(path, "unusable_row_inventory_partial")
            coverage = "partial"
        else:
            kept.append(line)
    return dict(raw, coverage=coverage, fields=kept)


def model_lines(carrier):
    if "coverage" not in carrier:
        if carrier.get("status") == "readable" and clean(carrier.get("field_name")).rstrip(":").strip() == "型号":
            yield carrier
        return
    if carrier["coverage"] in ("complete", "partial"):
        for line in carrier["fields"]:
            if clean(line["name"]).rstrip(":").strip() == "型号" and text_value(line["value"]):
                yield line


def same_print(a, b):
    if a["value"] != b["value"] or not bbox_ok(a.get("bbox")) or not bbox_ok(b.get("bbox")):
        return False
    first, second = a["bbox"], b["bbox"]
    # Matching text in two distinct areas is legitimate. Centers inside each
    # other's row boxes indicate two attributions of the same printed line.
    return all(other[i] <= (box[i] + box[i+2]) / 2 <= other[i+2]
               for box, other in ((first, second), (second, first)) for i in (0, 1))


def validated_pages(raw, task, schema, diagnostics, *, source_images=None, coordinates=None):
    validated = []
    for material, row in page_facts(raw, task, schema):
        if row is None:
            continue
        def note(path, issue):
            diagnostics.append(dict(material_id=material["material_id"], page_index=material["page_index"],
                                    field=path, issue=issue))
        if schema == "label_pages":
            from label_coordinates import image_size, normalize_label_page
            source = (source_images or {}).get((material["material_id"], material["page_index"]))
            row, entry = normalize_label_page(row, image_size(source))
            if coordinates is not None:
                coordinates.append(entry)
            validated.append(label_page(row, note))
        else:
            page = dict(row)
            for kind in ("package", "tag"):
                page[kind] = carrier(row.get(kind), kind, note)
            body = list(model_lines(page["package"]))
            tag = list(model_lines(page["tag"]))
            duplicates = [(a,b) for a in body for b in tag if same_print(a,b)]
            for kind, index in (("package", 0), ("tag", 1)):
                if duplicates:
                    note(kind + ".fields", "same_print_assigned_to_two_carriers")
                    scan = page[kind]
                    ambiguous_rows = [pair[index] for pair in duplicates]
                    if "coverage" in scan:
                        page[kind] = dict(scan, coverage="partial",
                                          fields=[line for line in scan["fields"] if line not in ambiguous_rows])
                    else:
                        page[kind] = {"status":"unknown", "value":None, "bbox":None}
            validated.append(page)
    return dict(raw, **{schema:validated})
