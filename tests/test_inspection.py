import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.inspection import default_state
from self_improve.project import git


class FirstVisitTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "app.py").write_text("raise RuntimeError('project code ran')\n")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        self.enterContext(patch.dict(os.environ, {"XDG_STATE_HOME": str(root / "state")}))

    def test_inspect_reads_the_commit_from_a_subdirectory_without_running_or_initializing(self):
        (self.repo / "app.py").write_text("def dirty(:")
        (self.repo / "child").mkdir()
        before = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(self.repo / "child"), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["entrypoints"], ["app.py"])
        self.assertEqual(report["python"]["modules_analyzed"], 1)
        self.assertEqual(report["python"]["unparsed"], [])
        self.assertTrue(report["discovery_note"])
        self.assertEqual(default_state(self.repo), default_state(self.repo / "child"))
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_inspect_accepts_a_committed_entry_file_and_keeps_the_checkout_unchanged(self):
        entry = self.repo / "app.py"
        entry.write_text("def dirty(:")
        worktrees = git(self.repo, "worktree", "list", "--porcelain")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report["selected_entry"], "app.py")
        self.assertEqual(report["revision"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertEqual(report["python"]["unparsed"], [])
        self.assertFalse(default_state(self.repo).exists())
        self.assertEqual(entry.read_text(), "def dirty(:")
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), worktrees)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry)]), 0)
        self.assertIn("Selected entry: app.py", output.getvalue())

    def test_inspect_uses_the_selected_commit_when_the_live_entry_is_a_directory(self):
        entry = self.repo / "app.py"
        file_revision = git(self.repo, "rev-parse", "HEAD").strip()
        entry.unlink()
        entry.mkdir()
        (entry / "nested.py").write_text("value = 1", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Replace the entry with a directory")

        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--json"]), 0)
        self.assertIsNone(json.loads(output.getvalue())["selected_entry"])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--revision", file_revision, "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")

    def test_inspect_checks_the_entry_against_the_selected_commit(self):
        entry = self.repo / "app.py"
        baseline = git(self.repo, "rev-parse", "HEAD").strip()
        git(self.repo, "rm", "app.py")
        git(
            self.repo,
            "-c", "user.name=Trial",
            "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false",
            "commit", "-qm", "retire entry",
        )
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(entry), "--revision", baseline, "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["selected_entry"], "app.py")
        entry.write_text("raise RuntimeError('an untracked file must stay unread')")
        with (
            contextlib.redirect_stderr(io.StringIO()) as error,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["inspect", str(entry), "--json"]), 1)
        self.assertIn("app.py is not a regular file in the selected commit", error.getvalue())
        self.assertEqual(output.getvalue(), "")
