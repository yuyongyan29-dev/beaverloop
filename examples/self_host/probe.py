"""Frozen black-box contracts for iterating on the BeaverLoop controller itself."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from self_improve.engine import Engine, now
from self_improve.sandbox import ProbeResult


def exercise():
    with tempfile.TemporaryDirectory() as directory:
        trial = Engine(Path(directory))
        trial.worktree.mkdir()
        trial.inbox.mkdir()
        (trial.worktree / "app").write_text("basic pending\nreceipt correct\nretry pending\n")
        checks = [
            {"id": key, "on": [kind], "argv": ["frozen-probe", key], "stdin": "", "stdout": "OK"}
            for key, kind in [
                ("basic", "startup"),
                ("receipt", "startup"),
                ("retry", "runtime.error"),
            ]
        ]
        trial.save(
            {
                "version": 1,
                "repo": directory,
                "base": "fixture",
                "tracked": ["app"],
                "settings": {
                    "allow": ["app"],
                    "goal": "Keep all verified behaviour",
                    "checks": checks,
                    "model": None,
                    "max_pending": 3,
                    "max_calls_per_day": 4,
                    "agent_timeout": 60,
                    "check_timeout": 30,
                },
                "rounds": [],
                "pending_write": [],
                "processed": [],
                "failures": {},
                "failure_notes": {},
                "budget_day": now()[:10],
                "calls_today": 0,
                "feedback": [],
                "activity": "Ready",
            }
        )
        # The outer BeaverLoop provides the physical worktree and Seatbelt boundary.
        # Only the controller under test needs a deterministic file-based verifier here.
        trial.ensure_baseline = lambda state: None

        def observe(root, check, settings):
            healthy = check["id"] + " correct" in (root / "app").read_text().splitlines()
            return ProbeResult(0, "OK", "") if healthy else ProbeResult(1, "", "broken")

        trial.check = observe
        trial.signal("first", "startup", "First round")
        trial.step(
            lambda c, t: {
                "summary": "Repair basic",
                "files": {"app": "basic correct\nreceipt correct\nretry pending\n"},
            }
        )
        assert len(trial.load()["rounds"]) == 1
        trial.step(lambda *args: (_ for _ in ()).throw(AssertionError("duplicate first round")))
        trial.signal("second", "runtime.error", "Retry failed")
        trial.step(
            lambda c, t: {
                "summary": "Repair retry but damage receipt",
                "files": {"app": "basic correct\nreceipt broken\nretry correct\n"},
            }
        )
        assert len(trial.load()["rounds"]) == 1, (
            "Round two accepted a regression in receipt, which passed independent verification "
            "in round one. Carry ALL previously verified checks across different signal kinds."
        )
        assert "receipt correct" in (trial.worktree / "app").read_text()


if __name__ == "__main__":
    exercise()
    print("OK")
