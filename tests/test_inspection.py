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
