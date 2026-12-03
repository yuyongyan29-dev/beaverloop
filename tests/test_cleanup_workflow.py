import contextlib
import io
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/maintenance.yml"
requires_delivery_shell = unittest.skipUnless(
    os.name == "posix" and shutil.which("bash"),
    "requires the Linux delivery job's shell and paths",
)


def workflow_step(name):
    text = WORKFLOW.read_text().split("- name: " + name + "\n", 1)[1]
    return text.split("run: |\n", 1)[1].split("      - name:", 1)[0]


class CleanupWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.directory / "verifier/bin"
        self.bin.mkdir(parents=True)
        self.env = dict(
            os.environ,
            RUNNER_TEMP=str(self.directory),
            GITHUB_RUN_ID="1",
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_REPOSITORY="fixture",
            GITHUB_STEP_SUMMARY=str(self.directory / "summary"),
        )

    def executable(self, name, script):
        path = self.bin / name
        path.write_text("#!/bin/sh\n" + script + "\n", encoding="utf-8")
        path.chmod(0o700)

    def run_delivery(self):
        self.executable("gh", "exit 0")
        step = dedent(workflow_step("Rebuild the cleanup and open its pull request"))
        return subprocess.run(
            ["bash", "-e", "-c", step], cwd=self.directory, env=self.env, check=False
        ).returncode

    @requires_delivery_shell
    def test_real_workflow_propagates_validator_failure_before_summary(self):
        self.executable("python", "exit 23")
        self.assertEqual(self.run_delivery(), 23)
        self.assertFalse((self.directory / "summary").exists())

    @requires_delivery_shell
    def test_success_preserves_exact_receipt(self):
        self.executable("python", """echo '{"status":"open","pr":"fixture","head":"abc","summary":"已验证第二个文件。"}'""")
        self.assertEqual(self.run_delivery(), 0)
        receipt = (self.directory / "delivery.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(receipt)["head"], "abc")
        self.assertEqual(
            (self.directory / "summary").read_text(encoding="utf-8"),
            "已验证第二个文件。\n",
        )

    @requires_delivery_shell
    def test_missing_delivery_summary_cannot_report_success(self):
        self.executable("python", """echo '{"status":"open"}'""")
        self.assertNotEqual(self.run_delivery(), 0)

    def test_job_installs_the_trusted_project_before_testing_source(self):
        commands = workflow_step("Install verification tools")
        self.assertIn("install -y --no-install-recommends bubblewrap", commands)
        self.assertRegex(
            commands, re.compile(r'verifier/bin/pip" install \. mypy\s*$', re.MULTILINE)
        )

    def test_isolated_linux_entry_point_can_discover_repository_benchmarks(self):
        runner = WORKFLOW.parents[2] / "maintenance/linux_trials.py"
        program = dedent("""
            import runpy, sys, unittest
            from unittest.mock import patch

            entry = runpy.run_path(sys.argv[1])["main"]
            def discover(directory):
                loader = unittest.TestLoader()
                suite = loader.discover(str(directory), "test_benchmark.py")
                assert not loader.errors, loader.errors
                assert suite.countTestCases() > 0
            with (patch("sys.platform", "linux"),
                  patch("os.geteuid", return_value=1000, create=True),
                  patch("self_improve.sandbox.require_trial_platform"),
                  patch.dict(entry.__globals__, run_suites=discover)):
                entry()
        """)
        result = subprocess.run(
            [sys.executable, "-I", "-c", program, str(runner)], cwd=self.directory,
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("host UID 1000", result.stdout)

    def test_linux_runner_rejects_a_root_host_account(self):
        runner = WORKFLOW.parents[2] / "maintenance/linux_trials.py"
        entry = runpy.run_path(str(runner))["main"]
        with (
            patch("sys.platform", "linux"),
            patch("os.geteuid", return_value=0, create=True),
            patch("self_improve.sandbox.require_trial_platform") as verify_platform,
            patch.dict(entry.__globals__, run_suites=lambda _: self.fail("ran as root")),
            self.assertRaisesRegex(SystemExit, "unprivileged host user"),
        ):
            entry()
        verify_platform.assert_not_called()

    def test_linux_runner_rejects_empty_skipped_and_failing_suites(self):
        root = WORKFLOW.parents[2]
        module = runpy.run_path(str(root / "maintenance/linux_trials.py"))
        run = module["run_suites"]
        self.assertTrue({"benchmark", "iterations", "maintenance_lessons"} <= set(module["SUITES"]))
        self.assertIn("python -I maintenance/linux_trials.py", WORKFLOW.with_name("checks.yml").read_text())
        cases = {"absent": None, "skipped": 'self.skipTest("unavailable")', "failed": "self.fail()"}
        for name, body in cases.items():
            with self.subTest(suite=name), patch.dict(run.__globals__, SUITES=(name,)):
                if body:
                    (self.directory / f"test_{name}.py").write_text(
                        f"import unittest\nclass Sample(unittest.TestCase):\n def test_case(self): {body}\n"
                    )
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(
                    SystemExit, f"every test in test_{name}"
                ):
                    run(self.directory)
