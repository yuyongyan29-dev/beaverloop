import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.engine import Engine
from self_improve.platforms import (
    APPKIT_SAMPLE,
    SAMPLE_ARGV,
    SAMPLE_EXPECTED,
    desktop_smoke,
    platform_status,
)
from self_improve.project import LoopError, git, write_json
from self_improve.sandbox import SandboxError


class PlatformTests(unittest.TestCase):
    def test_an_installed_tool_alone_never_marks_an_adapter_ready(self):
        with (
            patch(
                "self_improve.platforms.extension_status",
                return_value={"ready": False, "testing_browser_detected": True},
            ),
            patch(
                "self_improve.platforms.template_observation",
                side_effect=SandboxError("not isolated"),
            ),
            patch("self_improve.platforms._measure", side_effect=SandboxError("not isolated")),
        ):
            result = platform_status()
        self.assertTrue(result["browser_extension"]["testing_browser_detected"])
        self.assertTrue(all(not item["ready"] for item in result.values()))

    @unittest.skipUnless(sys.platform == "darwin", "the desktop adapter uses macOS AppKit")
    def test_trial_entry_runs_real_native_control_and_detects_wrong_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            (source / "app.js").write_text(APPKIT_SAMPLE, encoding="utf-8")
            git(source, "init", "-q")
            git(source, "add", "app.js")
            git(
                source,
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "Desktop fixture",
            )
            config = root / "config.json"
            write_json(
                config,
                {
                    "goal": "Exercise the native checkbox.",
                    "allow": ["app.js"],
                    "checks": [
                        {"id": "toggle", "argv": list(SAMPLE_ARGV), "stdout": SAMPLE_EXPECTED},
                        {"id": "wrong", "argv": list(SAMPLE_ARGV), "stdout": "unexpected\n"},
                        {"id": "cli", "argv": ["echo", "OK"], "stdout": "OK\n"},
                    ],
                },
            )
            engine = Engine(root / "trial")
            engine.initialize(source, config, "HEAD")
            proof = desktop_smoke(engine.directory, "toggle", samples=2)
            self.assertTrue(proof["passed"])
            self.assertEqual(len(proof["probe_elapsed_ms"]), 2)
            self.assertEqual(len(proof["peak_resident_bytes"]), 2)
            self.assertGreater(min(proof["peak_resident_bytes"]), 0)
            self.assertEqual(
                [entry["stdout"] for entry in proof["observations"]], [SAMPLE_EXPECTED] * 2
            )
            failure = desktop_smoke(engine.directory, "wrong", samples=2)
            self.assertFalse(failure["passed"])
            self.assertEqual(len(failure["observations"]), 1)
            with self.assertRaisesRegex(LoopError, "local .app"):
                desktop_smoke(engine.directory, "cli")
            with self.assertRaisesRegex(LoopError, "already present"):
                desktop_smoke(engine.directory, "unknown")
            self.assertEqual(git(source, "status", "--porcelain"), "")
            self.assertEqual(git(engine.worktree, "status", "--porcelain"), "")
