import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.project import LoopError, git
from self_improve.template_verification import verify_templates


class CommittedTemplateTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.page = self.repo / "pages" / "page.wxml"
        self.page.parent.mkdir()
        self.page.write_text("<view id='hint'>ok</view>")
        self.commit()
        self.sha = git(self.repo, "rev-parse", "HEAD").strip()
        self.config = root / "cases.json"
        self.visible = {
            "kind": "wechat-template",
            "file": "pages/page.wxml",
            "id": "hint",
            "data": {"show": True},
            "expect": "ok",
        }
        self.absent = {**self.visible, "data": {"show": False}, "expect_absent": True}
        del self.absent["expect"]

    def commit(self):
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "test fixture",
        )

    def configure(self, *specs):
        checks = [{"id": f"case-{i}", "platform": s} for i, s in enumerate(specs)]
        self.config.write_text(
            json.dumps({"goal": "Check hint", "allow": ["pages/page.wxml"], "checks": checks})
        )

    def test_all_cases_read_the_same_commit_after_head_moves(self):
        self.configure(self.visible, self.absent)
        original = self.page.read_bytes()
        self.page.write_text("uncommitted at the start")

        def worktrees():
            return [
                row
                for row in git(self.repo, "worktree", "list", "--porcelain").splitlines()
                if row.startswith("worktree ")
            ]

        before = worktrees()

        def observe(source, element, data, timeout):
            self.assertEqual(source.encode(), original)
            if data["show"]:
                self.commit()
                return {"count": 1, "text": "ok"}
            return {"count": 0, "text": ""}

        output = io.StringIO()
        with (
            patch("self_improve.template_verification.template_observation", side_effect=observe),
            contextlib.redirect_stdout(output),
        ):
            code = main(["verify-templates", str(self.page.parent), "--config", str(self.config)])
        receipt = json.loads(output.getvalue())
        self.assertEqual((code, receipt["revision"]), (0, self.sha))
        self.assertEqual(
            receipt["config_sha256"], hashlib.sha256(self.config.read_bytes()).hexdigest()
        )
        self.assertEqual([row["status"] for row in receipt["checks"]], ["passed", "passed"])
        self.assertEqual(
            {row["source_sha256"] for row in receipt["checks"]},
            {hashlib.sha256(original).hexdigest()},
        )
        self.assertEqual(before, worktrees())

    def test_mismatch_and_unavailable_evidence_are_listed_separately(self):
        self.configure(self.visible)
        with patch(
            "self_improve.template_verification.template_observation",
            return_value={"count": 0, "text": ""},
        ):
            code, receipt = verify_templates(self.repo, self.sha, self.config)
            self.assertEqual((code, receipt["checks"][0]["status"]), (1, "failed"))
            self.configure({**self.visible, "file": "missing.wxml"}, self.visible)
            code, receipt = verify_templates(self.repo, self.sha, self.config)
            self.assertEqual(code, 77)
            self.assertEqual([r["status"] for r in receipt["checks"]], ["unconfirmed", "failed"])

    def test_local_git_replacements_cannot_change_the_recorded_commit_contents(self):
        self.configure(self.visible)
        original = self.page.read_text()
        self.page.write_text("<view id='hint'>different revision</view>")
        self.commit()
        git(self.repo, "replace", self.sha, "HEAD")
        with patch(
            "self_improve.template_verification.template_observation",
            return_value={"count": 1, "text": "ok"},
        ) as compiler:
            code, receipt = verify_templates(self.repo, self.sha, self.config)
        self.assertEqual((code, receipt["revision"]), (0, self.sha))
        self.assertEqual(compiler.call_args.args[0], original)
        self.assertEqual(
            receipt["checks"][0]["source_sha256"], hashlib.sha256(original.encode()).hexdigest()
        )

    def test_committed_links_are_not_read_as_templates(self):
        (self.repo / "other.wxml").symlink_to("pages/page.wxml")
        self.commit()
        self.configure({**self.visible, "file": "other.wxml"})
        with patch("self_improve.template_verification.template_observation") as compiler:
            code, receipt = verify_templates(self.repo, "HEAD", self.config)
        self.assertEqual((code, receipt["checks"][0]["status"]), (77, "unconfirmed"))
        compiler.assert_not_called()

    def test_mixed_manifest_is_rejected_before_checking_anything(self):
        self.configure(self.visible)
        manifest = json.loads(self.config.read_text())
        manifest["checks"].append({"id": "command", "argv": ["some-command"], "stdout": "ok"})
        self.config.write_text(json.dumps(manifest))
        with (
            patch("self_improve.template_verification.template_observation") as compiler,
            self.assertRaises(LoopError),
        ):
            verify_templates(self.repo, "HEAD", self.config)
        compiler.assert_not_called()

    def test_template_with_an_additional_command_is_not_reported_as_verified(self):
        self.configure(self.visible)
        manifest = json.loads(self.config.read_text())
        manifest["checks"][0]["argv"] = ["some-command"]
        self.config.write_text(json.dumps(manifest))
        with self.assertRaises(LoopError):
            verify_templates(self.repo, "HEAD", self.config)
