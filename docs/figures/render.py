#!/usr/bin/env python3
"""Render a source-backed workflow as editable vectors and high-resolution PNG."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib as mpl

mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch
from matplotlib.path import Path as MplPath


INK = "#23394B"
MUTED = "#607484"
LINE = "#8497A5"
TEAL = "#287D83"
TONES = {
    "blue": ("#F2F6FB", "#B5C7DB"),
    "teal": ("#EEF7F5", "#91BBB9"),
}


def configure_fonts(font_dir: Path) -> str:
    for style in ("Regular", "Bold"):
        path = font_dir / f"NotoSansSC-{style}.ttf"
        if not path.is_file():
            raise RuntimeError("Run prepare_fonts.py before rendering the workflow")
        font_manager.fontManager.addfont(str(path))
    family = "Noto Sans SC"
    mpl.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": [family, "DejaVu Sans"],
        "svg.fonttype": "none",
        "pdf.fonttype": 42,
        "font.size": 7,
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
        "axes.linewidth": 0.65,
    })
    return family


def render(spec_path: Path, out: Path, font_dir: Path) -> dict:
    spec = json.loads(spec_path.read_text())
    family = configure_fonts(font_dir)
    default_width_mm = 183
    width, height = spec.get("width_mm", default_width_mm), spec["height_mm"]
    fig = plt.figure(figsize=(width / 25.4, height / 25.4), dpi=300)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set(xlim=(0, width), ylim=(0, height))
    ax.set_axis_off()
    texts = []
    bounds = []

    def text(x, y, value, *, size=7, weight="normal", color=INK, ha="left", ident=""):
        artist = ax.text(x, y, value, fontsize=size, fontweight=weight, color=color,
                         ha=ha, va="center", zorder=5)
        texts.append((ident or value, artist))
        return artist

    text(5, height - 8, spec["title"], size=12.2, weight="bold")
    text(5, height - 13.5, spec["subtitle"], size=7.1, color=MUTED)
    text(178, height - 7.6, "SYSTEM WORKFLOW", size=6.2, color=TEAL, ha="right")

    for section in spec["sections"]:
        y = section["y"]
        text(5, y, section["label"], size=8.8, weight="bold", color=TEAL)
        text(11, y, section["title"], size=7.7, weight="bold")
        text(178, y, section["right"], size=6.0, color=MUTED, ha="right")

    for node in spec["nodes"]:
        x, y, w, h = [node[key] for key in ("x", "y", "w", "h")]
        face, edge = TONES[node["tone"]]
        ax.add_patch(FancyBboxPatch(
            (x, y), w, h, boxstyle="round,pad=0,rounding_size=1.4",
            facecolor=face, edgecolor=edge, linewidth=0.7, zorder=2,
        ))
        if node["detail"]:
            positions = [(node["title"], y + h / 2 + 4.1, 7.5, "bold", INK),
                         (node["en"], y + h / 2, 6.1, "normal", MUTED),
                         (node["detail"], y + h / 2 - 4.1, 6.1, "normal", MUTED)]
        else:
            positions = [(node["title"], y + h * 0.66, 7.5, "bold", INK),
                         (node["en"], y + h * 0.31, 6.1, "normal", MUTED)]
        for index, (value, ty, size, weight, color) in enumerate(positions):
            artist = text(x + w / 2, ty, value, size=size, weight=weight, color=color,
                          ha="center", ident=f"{node['id']}:{index}")
            bounds.append((node["id"], artist, (x + 0.7, y + 0.6, x + w - 0.7, y + h - 0.6)))

    for wire in spec["edges"]:
        points = wire["points"]
        path = MplPath(points, [MplPath.MOVETO] + [MplPath.LINETO] * (len(points) - 1))
        knowledge = wire["kind"] == "knowledge"
        ax.add_patch(FancyArrowPatch(
            path=path, arrowstyle="-" if wire["kind"] == "merge" else "-|>",
            mutation_scale=6.7, linewidth=0.8,
            linestyle=(0, (2.2, 2.2)) if knowledge else "-",
            edgecolor=TEAL if knowledge else LINE,
            facecolor=TEAL if knowledge else LINE,
            capstyle="round", joinstyle="round", zorder=3,
        ))
        if wire["label"]:
            text(*wire["label_xy"], wire["label"], size=6.0, color=MUTED, ha="center")

    for note in spec["notes"]:
        text(note["x"], note["y"], note["text"], size=note["size"], color=MUTED)

    footer = spec["footer"]
    ax.add_patch(FancyBboxPatch(
        (5, footer["y"]), 173, footer["h"],
        boxstyle="round,pad=0,rounding_size=1.2",
        facecolor="#F6F8FA", edgecolor="#DBE3E9", linewidth=0.65,
    ))
    text(9, footer["y"] + footer["h"] / 2, footer["title"], size=6.8, weight="bold")
    text(35, footer["y"] + footer["h"] / 2, footer["text"], size=6.3, color=MUTED)
    text(5, 4 if spec["project"] == "aftercare" else 2.4, spec["legend"], size=6.0, color=MUTED)

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    inverse = ax.transData.inverted()
    overflow = []
    for ident, artist, box in bounds:
        bbox = artist.get_window_extent(renderer).transformed(inverse)
        if bbox.x0 < box[0] or bbox.y0 < box[1] or bbox.x1 > box[2] or bbox.y1 > box[3]:
            overflow.append({"node": ident, "label": artist.get_text()})
    overlaps = []
    for index, (name, artist) in enumerate(texts):
        first = artist.get_window_extent(renderer)
        for other_name, other in texts[index + 1:]:
            second = other.get_window_extent(renderer)
            if first.overlaps(second):
                overlaps.append([name, other_name])
    report = {
        "project": spec["project"], "font": family,
        "physical_size_mm": [width, height], "backend": "Python / matplotlib",
        "node_count": len(spec["nodes"]), "text_overflows": overflow,
        "text_overlaps": overlaps, "editable_svg_text": True,
        "editable_pdf_fonttype": 42, "png_dpi": 600,
        "type": "architecture schematic, not a quantitative result figure",
    }
    out.mkdir(parents=True, exist_ok=True)
    metadata = {"Title": spec["title"], "Creator": "Reproducible project workflow renderer"}
    fig.savefig(out / "workflow.svg", metadata={"Title": spec["title"], "Description": spec["caption"]})
    svg_path = out / "workflow.svg"
    svg_path.write_text("\n".join(line.rstrip() for line in svg_path.read_text().splitlines()) + "\n")
    fig.savefig(out / "workflow.pdf", metadata=metadata)
    fig.savefig(out / "workflow.png", dpi=600)
    fig.savefig(out / "workflow-preview.png", dpi=300)
    (out / "layout_qa.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    plt.close(fig)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=Path(__file__).with_name("workflow_spec.json"))
    parser.add_argument("--out", type=Path, default=Path(__file__).parent)
    parser.add_argument("--font-dir", type=Path, default=Path("/tmp/project-figure-fonts"))
    args = parser.parse_args()
    print(json.dumps(render(args.spec, args.out, args.font_dir), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
