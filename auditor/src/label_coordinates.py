"""Interpret R021 xyxy boxes in the coordinate system of each transmitted image."""
from copy import deepcopy
from io import BytesIO
from PIL import Image

from advanced_facts import bounded_list


def image_size(data):
    if data is None:
        return None
    try:
        with Image.open(BytesIO(data)) as image:
            return image.size
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def pixel_box(box, size):
    if not size or not isinstance(box, list) or len(box) != 4:
        return False
    if not all(type(x) in (int, float) for x in box):
        return False
    w, h = size
    return 0 <= box[0] < box[2] <= w and 0 <= box[1] < box[3] <= h


def box_owners(page):
    yield "bbox", page
    if isinstance(page.get("labels"), list):
        for i, label in enumerate(bounded_list(page["labels"])):
            if not isinstance(label, dict):
                continue
            yield f"labels[{i}].bbox", label
            for key in ("model", "number"):
                field = label.get(key)
                if isinstance(field, dict):
                    yield f"labels[{i}].{key}.bbox", field


def normalize_label_page(row, size):
    page = deepcopy(row)
    owners = [(path, owner) for path, owner in box_owners(page) if owner.get("bbox") is not None]
    boxes = [owner["bbox"] for _, owner in owners]
    unit = page.get("bbox_unit")
    if "bbox_unit" not in page:
        # Historic messages used normalized boxes by default. Infer pixel units only
        # when the entire page has consistent, in-bounds integer boxes outside [0,1].
        if boxes and all(pixel_box(b, size) and max(b) > 1 and all(type(x) is int for x in b) for b in boxes):
            unit = "pixels"
        else:
            unit = "normalized"
    log = {"material_id": page["material_id"], "page_index": page["page_index"],
           "image_size": size, "declared_unit": row.get("bbox_unit"), "interpreted_unit": unit,
           "boxes": []}
    for path, owner in owners:
        original = owner["bbox"]
        converted = None
        if unit == "normalized" and pixel_box(original, (1, 1)):
            converted = original
        elif unit == "pixels" and pixel_box(original, size):
            w, h = size
            converted = [original[0]/w, original[1]/h, original[2]/w, original[3]/h]
        log["boxes"].append({"field": path, "original": original, "normalized": converted})
        owner["bbox"] = converted
        if converted is None:
            if owner is page:
                page["complete"] = False
            elif path.endswith((".model.bbox", ".number.bbox")):
                owner.update(status="unknown", value=None)
            else:
                owner["boundary"] = "unclear"
    page["bbox_unit"] = "normalized"
    return page, log
