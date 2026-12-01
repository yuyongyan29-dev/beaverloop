import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/maintenance.yml"


def workflow_step(name):
    text = WORKFLOW.read_text().split("- name: " + name + "\n", 1)[1]
    return text.split("run: |\n", 1)[1].split("      - name:", 1)[0]


@unittest.skipUnless(shutil.which("bash"), "requires the GitHub job's shell")
class CleanupWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.directory / "verifier/bin"
        self.bin.mkdir(parents=True)
        self.executable("gh", "exit 0")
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
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(0o700)

    def run_delivery(self):
        step = dedent(workflow_step("Rebuild the cleanup and open its pull request"))
        return subprocess.run(
            ["bash", "-e", "-c", step], cwd=self.directory, env=self.env, check=False
        ).returncode

    def test_real_workflow_propagates_validator_failure_before_summary(self):
        self.executable("python", "exit 23")
        self.assertEqual(self.run_delivery(), 23)
        self.assertFalse((self.directory / "summary").exists())

    def test_success_preserves_exact_receipt(self):
        self.executable("python", """echo '{"status":"open","pr":"fixture","head":"abc","summary":"已验证第二个文件。"}'""")
        self.assertEqual(self.run_delivery(), 0)
        receipt = (self.directory / "delivery.json").read_text()
        self.assertEqual(json.loads(receipt)["head"], "abc")
        self.assertEqual((self.directory / "summary").read_text(), "已验证第二个文件。\n")

    def test_missing_delivery_summary_cannot_report_success(self):
        self.executable("python", """echo '{"status":"open"}'""")
        self.assertNotEqual(self.run_delivery(), 0)

    def test_job_installs_the_trusted_project_before_testing_source(self):
        commands = workflow_step("Install verification tools")
        self.assertRegex(
            commands, re.compile(r'verifier/bin/pip" install \. mypy\s*$', re.MULTILINE)
        )
