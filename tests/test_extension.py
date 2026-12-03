import io
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from self_improve.engine import Engine
from self_improve.extension import _BrowserPipe, _copy_popup, extension_smoke, testing_browser
from self_improve.local_budget import LocalBudgetError
from self_improve.project import LoopError, git

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "extension"


class StaticExtensionTests(unittest.TestCase):
    def test_browser_wait_checks_budget_without_waiting_for_the_full_deadline(self):
        process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO())
        budget = Mock()
        budget.check.side_effect = [None, LocalBudgetError("disk limit")]
        pipe = _BrowserPipe(process, time.monotonic() + 15, budget)
        with (
            patch("self_improve.extension.select.select", return_value=([], [], [])) as poll,
            self.assertRaisesRegex(LocalBudgetError, "disk limit"),
        ):
            pipe.call("Browser.getVersion", {})
        self.assertLessEqual(poll.call_args.args[-1], 1)

    def test_popup_subset_copies_only_checked_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "extension"
            target.mkdir()
            source = EXAMPLE / "popup"
            names = {p.name for p in source.iterdir()}
            self.assertEqual(_copy_popup(source, names, ".", target), "popup.html")
            self.assertEqual({p.name for p in target.iterdir()}, names)
            policy = json.loads((target / "manifest.json").read_text())["content_security_policy"]
            self.assertIn("connect-src 'none'", policy["extension_pages"])
            self.assertIn("script-src 'none'", policy["extension_pages"])
            with self.assertRaisesRegex(LoopError, "approved trial"):
                _copy_popup(source, names - {"popup.css"}, ".", target)

    def test_active_or_networked_content_is_rejected_before_browser_launch(self):
        for name, invalid in [
            ("popup.html", '<script src="popup.js"></script>'),
            ("popup.html", '<link rel="stylesheet" href="https://example.invalid/style.css">'),
            ("popup.html", '<div onclick="toggle()">Ready</div>'),
            ("popup.html", '<meta http-equiv="refresh" content="1">'),
            ("popup.css", "main { background-color: url(image.png); }"),
            ("popup.css", '@import "remote.css";'),
            (
                "manifest.json",
                json.dumps({"manifest_version": 3, "background": {"service_worker": "task.js"}}),
            ),
            (
                "manifest.json",
                json.dumps({"manifest_version": 3, "host_permissions": ["http://localhost/*"]}),
            ),
        ]:
            with self.subTest(name=name, value=invalid), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, target = root / "source", root / "target"
                shutil.copytree(EXAMPLE / "popup", source)
                target.mkdir()
                (source / name).write_text(invalid)
                with self.assertRaises(LoopError):
                    _copy_popup(source, {p.name for p in source.iterdir()}, ".", target)

    @unittest.skipUnless(testing_browser(), "full Playwright Chromium is not installed")
    def test_real_popup_reads_extension_origin_and_rendered_text_from_the_trial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "project"
            shutil.copytree(EXAMPLE / "popup", repo / "popup")
            git(repo, "init", "-q")
            git(repo, "add", ".")
            git(
                repo,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "Popup fixture",
            )
            engine = Engine(root / "trial")
            engine.initialize(repo, EXAMPLE / "config.json", "HEAD")
            proof = extension_smoke(engine.directory, "popup", "Ready to export")
            self.assertTrue(proof["passed"])
            self.assertRegex(proof["url"], r"^chrome-extension://[a-p]{32}/popup\.html$")
            self.assertEqual(proof["title"], "BeaverLoop Offline")
            self.assertIn("Ready to export", proof["text"])
            self.assertFalse(extension_smoke(engine.directory, "popup", "Missing text")["passed"])
            self.assertEqual(git(repo, "status", "--porcelain"), "")
            self.assertEqual(git(engine.worktree, "status", "--porcelain"), "")
