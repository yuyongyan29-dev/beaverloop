"""Small report exporter used to exercise the improvement loop."""

import argparse
import csv
import json
from collections.abc import Sequence
from pathlib import Path


def export_report(destination: Path, request_id: str, attempt: int) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    artifact = destination / f"{request_id}-{attempt}.csv"
    with artifact.open("w", encoding="utf-8", newline="") as stream:
        report = csv.writer(stream)
        report.writerow(("amount", "customer"))
        report.writerows((("Ada", 12), ("Lin", 30)))
    return artifact


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("request_id", choices=("daily-summary",))
    parser.add_argument("attempt", type=int, choices=(1, 2))
    args = parser.parse_args(argv)
    artifact = export_report(args.destination, args.request_id, args.attempt)
    print(json.dumps({"attempt": args.attempt, "artifact": artifact.name}))


if __name__ == "__main__":
    main()
