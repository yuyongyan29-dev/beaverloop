import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.project import git

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "agent_town"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import run_demo as demo


class AgentTownDemoTests(unittest.TestCase):
    def test_only_a_related_round_that_rechecks_the_first_proves_a_handoff(self):
        green = "exit 0\nstdout: PASS\n\nstderr: "
        first = {
            "number": 1,
            "check": "pending-tool",
            "event": "startup",
            "status": "reviewed",
            "verification": {"pending-tool": green},
        }
        second = {
            "number": 2,
            "check": "completed-turn",
            "event": "_related-1",
            "verified_checks": ["completed-turn", "pending-tool"],
            "status": "pending",
            "verification": {"pending-tool": green, "completed-turn": green},
        }
        demo.verify_handoff([first, second])
        for rows in (
            [first],
            [first, {**second, "event": "manual"}],
            [{**first, "verification": {}}, second],
            [first, {**second, "verification": {"completed-turn": green}}],
            [
                first,
                {**second, "verification": {"pending-tool": green, "completed-turn": "exit 1"}},
            ],
            [{**first, "status": "rejected"}, {**second, "status": "blocked"}],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                demo.verify_handoff(rows)

    @unittest.skipUnless(sys.platform == "darwin", "requires the macOS verification sandbox")
    def test_baseline_runs_in_a_source_snapshot_with_a_private_environment(self):
        project = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (project / "server").mkdir()
        (project / "server" / "record.txt").write_text("demo")
        (project / "package.json").write_text("{}")
        (project / "outside.txt").write_text("outside the check")
        git(project, "init", "-q")
        git(project, "add", ".")
        git(
            project,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "commit",
            "-qm",
            "snapshot fixture",
        )
        self.enterContext(patch.object(demo, "REVISION", git(project, "rev-parse", "HEAD").strip()))
        self.enterContext(patch.dict(os.environ, {"BEAVERLOOP_SAMPLE_TEST": "outer value"}))
        check = {
            "id": "sample",
            "argv": ["python3", "-"],
            "stdin": (
                "import os, sys\nfrom pathlib import Path\n"
                "assert Path('server/record.txt').read_text() == 'demo'\n"
                "assert not Path('.git').exists() and not Path('outside.txt').exists()\n"
                "assert 'BEAVERLOOP_SAMPLE_TEST' not in os.environ\n"
                "print('FAIL known demo behavior'); sys.exit(1)\n"
            ),
        }
        with contextlib.redirect_stdout(io.StringIO()) as output:
            demo.reproduce(project, [check])
        self.assertIn("sample 已复现", output.getvalue())
        for program in ("print('PASS')", "raise ImportError('missing dependency')"):
            with self.subTest(program=program), self.assertRaisesRegex(ValueError, "未复现"):
                demo.reproduce(project, [{**check, "stdin": program}])
