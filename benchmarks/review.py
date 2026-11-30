"""Attach an independent human assessment to a completed benchmark without rerunning Codex."""

import argparse
import json
from pathlib import Path

from self_improve.project import read_json


def correction_key(row, slots, arm):
    if (
        not isinstance(row, dict)
        or type(row.get("slot")) is not int
        or not 0 <= row["slot"] < slots
        or not isinstance(row.get("reason"), str)
        or not row["reason"].strip()
    ):
        raise ValueError(f"{arm}: every correction needs a valid slot and a reason.")
    return row["slot"], row["reason"].strip()


def score(report, reviews):
    arms = report["arms"]
    if report["status"] != "complete" or not isinstance(reviews, dict) or set(reviews) != set(arms):
        raise ValueError("Supply one reviewed list for every arm of a complete run.")
    scores = {}
    for name, entries in reviews.items():
        if not isinstance(entries, list):
            raise TypeError(f"{name}: use a list of distinct corrections, or [] after review.")
        keys = {correction_key(row, len(report["schedule"]), name) for row in entries}
        if len(keys) != len(entries):
            raise ValueError(f"{name}: remove duplicate corrections for the same slot and reason.")
        scores[name] = {
            **arms[name]["metrics"],
            "human_corrections": len(entries),
            "review_notes": entries,
        }
    return {"revision": report["revision"], "initial_tree": report["initial_tree"], "arms": scores}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("reviews", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            score(read_json(args.result), read_json(args.reviews)), ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()
