"""Independent synthetic observations for deterministic and loopback acceptance."""
from copy import deepcopy
from pathlib import Path
import struct
import zlib


BOX = [.12, .20, .88, .82]
LINE = [.25, .32, .74, .43]
NUMBER = [.25, .49, .74, .60]
COLORS = [(15, 68, 58), (58, 115, 105), (22, 45, 52)]


def field(value, name, bbox=LINE, status="readable"):
    return {"status": status, "value": value,
            "line": f"{name}：{value}" if value is not None else None, "bbox": bbox}


def label(carrier="tag"):
    return {"kind": "label", "coverage": "complete", "bbox": BOX, "validity": "active",
            "validity_bbox": None, "carrier": carrier, "connection": "attached", "connection_bbox": BOX,
            "fields": {"model": field("SYN-9", "型号"), "number": field("QLAB-123456", "材料编号", NUMBER)}}


def proof():
    return {"kind": "certificate", "coverage": "complete", "bbox": BOX, "validity": "active",
            "validity_bbox": None, "fields": {
                "number": field("QLAB-123456", "材料编号", NUMBER),
                "models": field("SYN-9", "覆盖型号"), "start": field("2031-01-01", "有效起始日"),
                "end": field("2031-07-04", "有效截止日")}}


def page(*objects):
    return {"coverage": "complete", "region": BOX, "objects": list(objects)}


def material(identity, role, image_index):
    return {"material_id": identity, "role": role, "page_index": 1,
            "media_type": "image/png", "relative_path": f"assets/{image_index}.png"}


def b_task(version="3.0"):
    return {"audit_unit_id": f"synthetic-b001-{version}", "sample_id": "synthetic-light",
            "rule_id": "B001", "rule_version": version, "review_date": "2031-07-04",
            "metadata": {"market": "Q", "category": "桌面灯", "power_mode": "可充电",
                         "declared_model": "syn 9", "package_longest_edge_mm": 90},
            "materials": [material("tag", "package_photos", 0), material("proof", "certificate_pages", 1)]}


def r_task():
    return {"audit_unit_id": "synthetic-r050", "sample_id": "synthetic-kit",
            "rule_id": "R050", "rule_version": "3.0", "review_date": "2031-07-04",
            "metadata": {"declared_components": [{"component_id": "A", "model": "X-10"},
                                                 {"component_id": "B", "model": "X-20"}]},
            "materials": [material("matrix", "certificate_pages", 2)]}


def matrix(states=(("present", "absent"), ("absent", "present"))):
    def anchors(values):
        return [{"value": value, "bbox": None} for value in values]

    return {"kind": "matrix", "coverage": "complete", "bbox": BOX,
            "rows": anchors(("A", "B")), "columns": anchors(("X-10", "X-20")),
            "legend": {"present": "有记录", "absent": "无记录", "bbox": None},
            "cells": [[{"status": status, "bbox": [.3 + j * .25, .33 + i * .23,
                                                   .55 + j * .25, .56 + i * .23]}
                       for j, status in enumerate(row)] for i, row in enumerate(states)]}


def matrix_page(table=None):
    return {"coverage": "complete", "region": BOX, "tables": [table or matrix()]}


def png(index):
    """Render document shapes from the same authored fixture geometry."""
    width, height = 480, 360
    pixels = bytearray([244, 248, 245] * width * height)

    def rectangle(coords, color):
        x1, y1, x2, y2 = (round(value * dimension)
                          for value, dimension in zip(coords, (width, height, width, height)))
        for y in range(y1, y2):
            start = (y * width + x1) * 3
            pixels[start:start + (x2 - x1) * 3] = bytes(color) * (x2 - x1)

    ink = COLORS[index]
    rectangle(BOX, (212, 234, 223))
    rectangle([.15, .22, .85, .28], ink)
    if index == 2:
        for row in matrix()["cells"]:
            for cell in row:
                x1, y1, x2, y2 = cell["bbox"]
                rectangle(cell["bbox"], ink)
                rectangle([x1 + .004, y1 + .004, x2 - .004, y2 - .004], (255, 255, 255))
                if cell["status"] == "present":
                    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
                    for step in range(-10, 11):
                        half = (100 - step * step) ** .5 / width
                        rectangle([cx - half, cy + step / height,
                                   cx + half, cy + (step + 1) / height], ink)
    else:
        for coords in (LINE, NUMBER):
            x1, y1, x2, y2 = coords
            rectangle(coords, (255, 255, 255))
            for digit in range(13):
                left = x1 + .015 + .033 * digit
                rectangle([left, y1 + .025, left + .015, y2 - .025], ink)
    rectangle([.04, .91, .08 + index * .03, .95], ink)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    scanlines = b"".join(b"\0" + pixels[y * width * 3:(y + 1) * width * 3] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b"")


def fixture_files(root):
    directory = Path(root) / "assets"
    directory.mkdir(parents=True, exist_ok=True)
    responses = (page(label()), page(proof()), matrix_page())
    by_image = {}
    for index, response in enumerate(responses):
        image = png(index)
        (directory / f"{index}.png").write_bytes(image)
        by_image[image] = deepcopy(response)
    return [b_task(), b_task("3.1"), r_task()], by_image
