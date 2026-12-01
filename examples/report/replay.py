"""Replay verified report patches and check the real CLI after each step."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check(project: Path, mode: str, step: str, code: int, output: str) -> None:
    result = subprocess.run(
        [sys.executable, "-I", str(project / "probe.py"), mode],
        capture_output=True,
        text=True,
        check=False,
    )
    actual = result.stdout if code == 0 else result.stderr
    if result.returncode != code or actual.strip() != output:
        raise RuntimeError(
            f"{step}, {mode}: expected exit {code} and output {output!r}.\n"
            f"Got exit {result.returncode}, stdout {result.stdout!r}, stderr {result.stderr!r}."
        )
    print(f"{step} | {mode}: {actual.strip()}", flush=True)


def main() -> None:
    sample = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="beaverloop-report-replay-") as directory:
        project = Path(directory)
        for filename in ("report.py", "probe.py"):
            shutil.copyfile(sample / "project" / filename, project / filename)

        check(
            project,
            "normal",
            "Baseline",
            1,
            "incorrect report rows: [['amount', 'customer'], ['Ada', '12'], ['Lin', '30']]",
        )
        check(project, "retry", "Baseline", 1, "expected one report file, found 2")
        for number in (1, 2):
            subprocess.run(
                ["git", "apply", str(sample / f"round-{number}.patch")],
                cwd=project,
                check=True,
            )
            check(project, "normal", f"Round {number}", 0, "OK")
            if number == 1:
                check(project, "retry", "Round 1", 1, "expected one report file, found 2")
            else:
                check(project, "retry", "Round 2", 0, "OK")


if __name__ == "__main__":
    main()
