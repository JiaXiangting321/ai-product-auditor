#!/usr/bin/env python3
"""Prepare checksum-pinned Noto Sans SC TrueType fonts for editable PDF output."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import urllib.request

from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont


URL = "https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf"
EXPECTED_SHA256 = "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("/tmp/project-figure-fonts"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    source = args.out / "NotoSansSC-Variable.ttf"
    if not source.is_file():
        with urllib.request.urlopen(URL, timeout=90) as response:
            source.write_bytes(response.read())
    if hashlib.sha256(source.read_bytes()).hexdigest() != EXPECTED_SHA256:
        raise RuntimeError("Font checksum changed; review the official source before updating")
    for weight, style in [(400, "Regular"), (700, "Bold")]:
        destination = args.out / f"NotoSansSC-{style}.ttf"
        font = instantiateVariableFont(TTFont(source), {"wght": weight}, inplace=True)
        for name_id, value in {1: "Noto Sans SC", 2: style, 4: f"Noto Sans SC {style}",
                               6: f"NotoSansSC-{style}", 16: "Noto Sans SC", 17: style}.items():
            for platform, encoding, language in [(3, 1, 0x409), (1, 0, 0)]:
                font["name"].setName(value, name_id, platform, encoding, language)
        font["OS/2"].usWeightClass = weight
        font["OS/2"].fsSelection = (font["OS/2"].fsSelection & ~0x60) | (0x20 if weight == 700 else 0x40)
        font["head"].macStyle = (font["head"].macStyle & ~1) | int(weight == 700)
        font.save(destination)
        print(f"Prepared Noto Sans SC {style}", flush=True)


if __name__ == "__main__":
    main()
