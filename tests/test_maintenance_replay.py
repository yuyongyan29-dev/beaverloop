import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
import report


class ReplayMergeTests(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("remote", "add", "origin", str(self.repo))
        self.enterContext(patch.object(report, "ROOT", self.repo))
        self.base = self.commit("project.py", "original = 1")
        self.git("branch", "starting-point", self.base)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def commit(self, name, text):
        file = self.repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.git("add", name)
        self.git("commit", "-qm", name)
        return self.git("rev-parse", "HEAD")

    def propose(self, path, same_tree=True):
        head = self.commit(path, "revised = 2")
        tree = self.git("rev-parse", "HEAD^{tree}" if same_tree else "starting-point^{tree}")
        merged = self.git("commit-tree", tree, "-p", self.base, "-m", "squash")
        self.git("update-ref", "refs/pull/1/head", head)
        self.git("checkout", "-q", "--detach", merged)
        return {"head": {"sha": head}, "merge_commit_sha": merged, "number": 1}

    def test_real_squash_content_and_clean_policy_create_a_precedent(self):
        self.assertTrue(report.clean_merge(self.propose("project.py")))

    def test_passing_tests_do_not_override_a_change_to_trusted_rules(self):
        self.assertFalse(report.clean_merge(self.propose("tests/requirements.py")))

    def test_other_squash_tree_is_ineligible(self):
        self.assertFalse(report.clean_merge(self.propose("project.py", same_tree=False)))
