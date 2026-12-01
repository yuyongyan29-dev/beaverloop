"""Exercise the Linux trial paths that must run on PRs and before delivering a cleanup."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

SUITES = (
    "sandbox", "cli", "engine", "structure_proof", "structural_trial", "iterations", "updates",
    "pytest_trials", "inspection", "check_evidence", "import_cycle",
    "benchmark", "maintenance_lessons", "cleanup_workflow", "self_maintainability",
)


def run_suites(directory: Path) -> None:
    loader = unittest.TestLoader()
    runner = unittest.TextTestRunner(verbosity=2)
    for name in SUITES:
        pattern = f"test_{name}.py"
        tests = loader.discover(str(directory), pattern)
        result = runner.run(tests)
        if not result.testsRun or result.skipped or not result.wasSuccessful():
            raise SystemExit(f"Linux requires every test in {pattern} to run and pass.")


def main() -> None:
    if sys.platform != "linux":
        raise SystemExit("Run the Linux trial checks on Linux.")
    uid = os.geteuid()
    if uid == 0:
        raise SystemExit("Run the Linux trial checks as an unprivileged host user.")

    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "src"), str(root)]
    from self_improve.sandbox import require_trial_platform

    print(f"Linux trial verification is running as host UID {uid}.", flush=True)
    require_trial_platform("start")
    run_suites(root / "tests")


if __name__ == "__main__":
    main()
