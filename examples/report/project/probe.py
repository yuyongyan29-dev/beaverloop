"""Independently verify the exporter from its command-line entry point."""

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

EXPECTED_ROWS = [["customer", "amount"], ["Ada", "12"], ["Lin", "30"]]
REQUEST_ID = "daily-summary"
EXPORTER = Path(__file__).with_name("report.py")
SAVED_REPORT_TIME_NS = 1_700_000_000_000_000_000


@dataclass(frozen=True)
class Observation:
    files: tuple[str, ...]
    rows: list[list[str]]
    acknowledgements: tuple[str, ...]
    rewrote_saved_report: bool


def observe(attempts: tuple[int, ...]) -> Observation:
    with tempfile.TemporaryDirectory(prefix="report-output-") as directory:
        destination = Path(directory)
        acknowledgements = []
        for attempt in attempts:
            response = subprocess.run(
                (sys.executable, str(EXPORTER), directory, REQUEST_ID, str(attempt)),
                capture_output=True,
                text=True,
                check=True,
            )
            receipt = json.loads(response.stdout)
            if not isinstance(receipt, dict) or receipt.get("attempt") != attempt:
                raise ValueError(f"missing acknowledgement for attempt {attempt}")
            artifact = receipt.get("artifact")
            if not isinstance(artifact, str) or Path(artifact).name != artifact:
                raise ValueError(f"invalid artifact in receipt for attempt {attempt}")
            artifact_path = destination / artifact
            if not artifact_path.is_file():
                raise ValueError(f"missing report file for attempt {attempt}")
            if attempt == 1 and len(attempts) > 1:
                # Identical CSV bytes would otherwise hide a second write.
                os.utime(artifact_path, ns=(SAVED_REPORT_TIME_NS, SAVED_REPORT_TIME_NS))
            acknowledgements.append(artifact)

        files = tuple(sorted(path.name for path in destination.iterdir()))
        rows: list[list[str]] = []
        if len(files) == 1:
            with (destination / files[0]).open(encoding="utf-8", newline="") as stream:
                rows = list(csv.reader(stream))
        saved_report = destination / acknowledgements[0]
        rewrote_saved_report = len(attempts) > 1 and (
            not saved_report.is_file() or saved_report.stat().st_mtime_ns != SAVED_REPORT_TIME_NS
        )
        return Observation(files, rows, tuple(acknowledgements), rewrote_saved_report)


def verify(observation: Observation) -> None:
    if len(observation.files) != 1:
        raise ValueError(f"expected one report file, found {len(observation.files)}")
    if any(artifact != observation.files[0] for artifact in observation.acknowledgements):
        raise ValueError("all attempts must acknowledge the same report")
    if observation.rewrote_saved_report:
        raise ValueError("retry overwrote the report already saved by the first attempt")
    if observation.rows != EXPECTED_ROWS:
        raise ValueError(f"incorrect report rows: {observation.rows!r}")


def duplicate_write_message(observation: Observation) -> str | None:
    if len(observation.files) > 1:
        return f"Retry produced {len(observation.files)} files for {REQUEST_ID}."
    if observation.rewrote_saved_report:
        return f"Retry rewrote the report already saved for {REQUEST_ID}."
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("normal", "retry", "observe-retry"))
    args = parser.parse_args()
    attempts = (1,) if args.mode == "normal" else (1, 2)
    try:
        observation = observe(attempts)
        if args.mode == "observe-retry":
            message = duplicate_write_message(observation)
            if message:
                print(json.dumps({"kind": "report.retry", "message": message}))
        else:
            verify(observation)
            print("OK")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
