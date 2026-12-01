"""Compare independently evaluated runs on exactly the same public units."""
import argparse
from pathlib import Path

from vision import read_json, write_json


def compare(old, new):
    groups = {}
    for name, before in old["groups"].items():
        after = new["groups"][name]
        ids = set(before["outcomes"])
        if ids != set(after["outcomes"]):
            raise ValueError(f"Different evaluation units in {name}")
        left, right = set(before["correct_ids"]), set(after["correct_ids"])
        groups[name] = dict(fixed=sorted(right-left), regressions=sorted(left-right),
                            unchanged_correct=sorted(left & right), unchanged_incorrect=sorted(ids-left-right))
    if old["groups"].keys() != new["groups"].keys():
        raise ValueError("Different rule versions")
    return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("baseline", "candidate", "out"):
        parser.add_argument("--" + key, required=True, type=Path)
    args = parser.parse_args()
    write_json(args.out, compare(read_json(args.baseline), read_json(args.candidate)))
