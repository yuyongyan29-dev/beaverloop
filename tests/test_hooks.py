import json
import os
import runpy
import shlex
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from self_improve.engine import Engine
from self_improve.project import git

ROOT = Path(__file__).resolve().parents[1]
handle = runpy.run_path(str(ROOT / "hooks" / "trial.py"))["handle"]


class HookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        (self.repo / "app.py").write_text("ok\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        self.engine = Engine(self.root / "trial with space")
        self.engine.initialize(self.repo, ROOT / "examples/report/config.json", "HEAD")
        self.data = self.root / "plugin data"
        environment = patch.dict(os.environ, PLUGIN_DATA=str(self.data))
        environment.start()
        self.addCleanup(environment.stop)

    def event(self, name, cwd=None, session_id="trial-session", **extra):
        return handle(
            {
                "hook_event_name": name,
                "session_id": session_id,
                "cwd": str(cwd or self.engine.worktree),
                **extra,
            }
        )

    def start(self):
        return self.event("SessionStart")["hookSpecificOutput"]["additionalContext"]

    def test_start_returns_feedback_and_queue_from_a_nested_worktree_directory(self):
        folder = self.engine.worktree / "nested"
        folder.mkdir()
        state = self.engine.load()
        state["feedback"] = ["keep existing wording"]
        state["rounds"] = [
            {"status": "pending", "number": 1, "check": "normal", "summary": "repair heading"}
        ]
        self.engine.save(state)
        text = self.event("SessionStart", cwd=folder)["hookSpecificOutput"]["additionalContext"]
        summary = json.loads(text.splitlines()[-1])
        self.assertEqual(summary["review_feedback"], ["keep existing wording"])
        self.assertEqual(summary["pending_rounds"][0]["summary"], "repair heading")
        self.assertEqual(summary["queued_signals"], 1)
        self.assertEqual(
            self.event("SessionStart", cwd=self.engine.directory)["hookSpecificOutput"][
                "hookEventName"
            ],
            "SessionStart",
        )

    def test_unbound_checkout_has_no_hook_output_or_files(self):
        self.assertEqual(self.event("SessionStart", cwd=self.repo), {})
        self.assertEqual(
            self.event("PreToolUse", cwd=self.engine.worktree, tool_name="apply_patch"), {}
        )
        self.assertEqual(self.event("Stop", cwd=self.repo, stop_hook_active=False), {})
        self.assertFalse(self.data.exists())

    def test_direct_edits_and_arbitrary_commands_block_even_when_the_tool_changes_workdir(self):
        self.start()
        target = self.engine.directory / "state.json"
        for name, args in [
            ("apply_patch", {"command": str(target)}),
            ("Bash", {"command": "git checkout main"}),
            ("Bash", {"command": "python3"}),
            ("mcp__fs__write", {"path": str(target)}),
            ("Bash", {"command": f"beaverloop --state {self.repo} status"}),
            ("Bash", {"command": f"beaverloop --state {self.engine.directory} status --unused"}),
            ("Bash", {"command": "git diff ; echo extra"}),
        ]:
            with self.subTest(name=name, args=args):
                decision = self.event("PreToolUse", cwd=self.repo, tool_name=name, tool_input=args)
                self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(
            self.event("PreToolUse", session_id="other", cwd=self.repo, tool_name="Bash"), {}
        )

    def test_supported_commands_are_rebuilt_with_literal_arguments_and_scoped_paths(self):
        self.start()
        prefix = ["beaverloop", "--state", str(self.engine.directory)]

        def rewritten(command):
            result = self.event(
                "PreToolUse", cwd=self.repo, tool_name="Bash", tool_input={"command": command}
            )
            out = result["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "allow")
            return out["updatedInput"]["command"]

        runner = "/opt/beaverloop/bin/beaverloop"
        with patch("shutil.which", return_value=runner):
            for rest in (
                ["status"],
                ["status", "--summary"],
                ["run"],
                ["resume"],
                ["signal", "event", "feedback", "hello"],
                ["accept", "1"],
                ["reject", "2", "--reason", "keep `old` wording; ok"],
            ):
                self.assertEqual(
                    rewritten(shlex.join(prefix + rest)), shlex.join([runner, *prefix[1:], *rest])
                )
        diff = shlex.split(rewritten("git diff"))
        self.assertIn(str(self.engine.worktree), diff)
        self.assertIn(self.engine.load()["base"], diff)
        self.assertIn("--no-ext-diff", diff)

    def test_stop_continues_only_once_and_only_when_runnable(self):
        self.start()

        def stop(active=False):
            return self.event("Stop", stop_hook_active=active)

        self.assertEqual(stop()["decision"], "block")
        self.assertEqual(stop(True), {})
        for role in ("watcher", "controller"):
            with self.engine.controller(role):
                self.assertEqual(stop(), {})
        marker = self.engine.directory / "stop.requested"
        marker.touch()
        self.assertEqual(stop(), {})
        marker.unlink()
        state = self.engine.load()
        for change in (
            {"processed": ["startup"]},
            {"pause_reason": "repeated reversal"},
            {"activity": "Controller stopped: broken check"},
            {"rounds": [{"status": "pending"}] * state["settings"]["max_pending"]},
            {
                "budget_day": datetime.now(UTC).date().isoformat(),
                "calls_today": state["settings"]["max_calls_per_day"],
            },
        ):
            with self.subTest(change=change):
                self.engine.save({**state, **change})
                self.assertEqual(stop(), {})
