import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from self_improve.delivery import export_reviewed
from self_improve.devices import wechat_template
from self_improve.engine import Engine
from self_improve.project import LoopError, git, write_json
from self_improve.updates import observe_revision

CORRECT = '<text id="label">correct</text>'
OLD = '<text id="label">old</text>'


class TemplateTrialTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "source"
        (self.repo / "pages").mkdir(parents=True)
        self.templates = [f"pages/{page}.wxml" for page in ("first", "second", "third")]
        checks = []
        for index, name in enumerate(self.templates):
            (self.repo / name).write_text(CORRECT if index == 2 else OLD)
            checks.append(
                {
                    "id": f"page-{index}",
                    "platform": {
                        "kind": "wechat-template",
                        "file": name,
                        "data": {},
                        "id": "label",
                        "expect": "correct",
                    },
                }
            )
        self.config = {"goal": "Correct template labels", "allow": self.templates, "checks": checks}
        (self.repo / "unrelated.txt").write_text("private project input")
        (self.repo / "design.md").write_text("Keep the product wording consistent.\n")
        (self.repo / "unrelated-link").symlink_to("unrelated.txt")
        (self.repo / "broken-link").symlink_to("absent")
        (self.repo / "directory-link").symlink_to("pages")
        git(self.repo, "init", "-q")
        self.commit()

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
            "Template fixture",
        )

    def trial(self, name, config):
        config_path = self.root / (name + ".json")
        write_json(config_path, config)
        engine = Engine(self.root / name)
        engine.initialize(self.repo, config_path, "HEAD")
        return engine

    def test_named_inputs_follow_proposals_recovery_rejection_export_and_new_revisions(self):
        engine = self.trial("trial", self.config)
        self.assertIn("broken-link", engine.load()["tracked"])
        check = Engine.check

        def verify(directory, contract, settings):
            self.assertEqual(
                {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()},
                set(self.templates),
            )
            return check(directory, contract, settings)

        def propose(context, timeout):
            self.assertEqual(set(context["sources"]), set(self.templates))
            return {
                "files": {context["failed_check"]["platform"]["file"]: CORRECT},
                "summary": "Fix label",
            }

        self.enterContext(patch.object(Engine, "check", side_effect=verify))
        self.enterContext(
            patch(
                "self_improve.devices.template_observation",
                side_effect=lambda source, *_: {"count": 1, "text": fromstring(source).text},
            )
        )
        with (
            patch.object(engine, "verify_proposal", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            engine.step(propose)
        engine = Engine(engine.directory)
        self.assertTrue(engine.step(lambda *_: self.fail("The existing proposal should be reused")))
        self.assertTrue(engine.step(propose))
        engine.review(1, None)
        engine.review(2, "Keep the second label")
        self.assertEqual((engine.worktree / self.templates[1]).read_text(), OLD)
        self.assertEqual(engine.load()["rounds"][0]["verified_checks"], ["page-0", "page-2"])

        target = export_reviewed(engine, self.root / "export")
        self.assertEqual((target / self.templates[0]).read_text(), CORRECT)
        self.assertEqual((target / self.templates[1]).read_text(), OLD)
        self.assertTrue((target / "unrelated-link").is_symlink())
        self.assertEqual(
            git(target, "diff", "--name-only", "HEAD^", "HEAD").splitlines(), self.templates[:1]
        )
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        (self.repo / self.templates[0]).write_text(CORRECT)
        self.commit()
        successor = observe_revision(engine)
        self.assertEqual(successor.load()["inherited_guards"], ["page-0", "page-2"])

    def test_nonordinary_or_absent_committed_template_cannot_be_verified(self):
        first, second, third = self.templates
        (self.repo / first).unlink()
        (self.repo / first).symlink_to(Path(third).name)
        (self.repo / second).unlink()
        self.commit()
        git(self.repo, "config", "core.symlinks", "false")
        engine = self.trial("trial", self.config)
        self.assertFalse((engine.worktree / first).is_symlink())
        with (
            patch("self_improve.devices.template_observation") as compiler,
            self.assertRaisesRegex(LoopError, first),
        ):
            wechat_template(engine, first, "label", None, {})
        compiler.assert_not_called()
        with patch.object(Engine, "check") as check, self.assertRaises(LoopError) as caught:
            engine.step(lambda *_: self.fail("Unexpected proposal"))
        self.assertIn(first, str(caught.exception))
        self.assertIn(second, str(caught.exception))
        check.assert_not_called()

    def test_wider_contracts_and_discovery_still_use_the_full_checkout(self):
        command = copy.deepcopy(self.config)
        command["checks"].append({"id": "script", "argv": ["cat", "unrelated.txt"], "stdout": ""})
        preview = copy.deepcopy(self.config)
        preview["checks"][0].update(preview=["cat", "unrelated.txt"], area="page")
        variants = {
            "command": command,
            "preview": preview,
            "extra": {**self.config, "allow": [*self.templates, "unrelated.txt"]},
            "glob": {**self.config, "allow": ["pages/*.wxml"]},
            "design-context": {**self.config, "frontend_references": ["design.md"]},
        }
        for name, config in variants.items():
            with self.subTest(name=name):
                engine = self.trial(name, config)
                with self.assertRaisesRegex(LoopError, "Snapshot link cannot be resolved: broken-link"):
                    engine.step(lambda *_: self.fail("Unexpected proposal"))
        with patch("self_improve.engine.discover_config", return_value=self.config):
            engine = Engine(self.root / "discovered")
            engine.initialize(self.repo, None, "HEAD")
        with self.assertRaisesRegex(LoopError, "Snapshot link cannot be resolved: broken-link"):
            engine.step(lambda *_: self.fail("Unexpected proposal"))
