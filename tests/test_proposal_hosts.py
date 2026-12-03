import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.agent import host_proposer, proposal_source
from self_improve.engine import load_settings
from self_improve.project import LoopError


class TextHosts(unittest.TestCase):
    def test_each_host_receives_only_its_supported_no_tool_flags_and_stdin(self):
        expected = {
            "pi": {"--no-mcp", "--no-prompt-templates", "--no-themes", "--no-approve"},
            "omp": {"--mode", "text", "--no-rules", "--no-title", "--offline"},
        }
        shared = {
            "--print",
            "--no-tools",
            "--no-session",
            "--no-skills",
            "--no-extensions",
            "--no-context-files",
        }
        for host, flags in expected.items():
            with self.subTest(host=host), tempfile.TemporaryDirectory() as directory:
                executable = Path(directory) / host
                executable.write_text(
                    f"#!{sys.executable}\nimport json,sys\n"
                    f"assert set(sys.argv[1:-2]) == {shared | flags!r}\n"
                    "assert sys.argv[-2:] == ['--model','selected']\n"
                    "assert 'previous' in sys.stdin.read()\n"
                    "print(json.dumps({'summary':'render','edits':[{'path':'view','old':'previous','new':'current'}]}))\n"
                )
                executable.chmod(0o700)
                with patch.dict(os.environ, {"PATH": directory + os.pathsep + os.environ["PATH"]}):
                    result = host_proposer(host, "selected")({"sources": {"view": "previous"}}, 5)
                self.assertEqual(result["files"], {"view": "current"})

    def test_empty_model_name_records_the_same_default_as_an_omitted_model(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            for host in ("codex", "pi", "omp"):
                with self.subTest(host=host):
                    config.write_text(json.dumps({
                        "goal": "Read expected output", "host": host, "model": "",
                        "allow": ["view"], "checks": [
                            {"id": "output", "argv": ["echo", "OK"], "stdout": "OK\n"},
                        ],
                    }))
                    settings = load_settings(config)
                    proposer = host_proposer(settings["host"], settings["model"])
                    self.assertEqual(proposal_source(proposer), {"host": host, "model": None})
                    self.assertEqual(proposal_source(host_proposer(host, None)), {"host": host, "model": None})

    def test_unknown_host_cannot_run_a_command(self):
        with self.assertRaises(LoopError):
            host_proposer("/bin/echo", None)
