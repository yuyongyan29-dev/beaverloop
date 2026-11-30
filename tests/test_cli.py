import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.cli import main, start, watch
from self_improve.sandbox import SandboxError


class WatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.stop = self.directory / "stop.requested"
        self.steps: list[int] = []
        self.engine = SimpleNamespace(
            directory=self.directory,
            load=lambda: {"settings": {"model": None}},
            controller=lambda *_: contextlib.nullcontext(),
            step=self.step,
        )

    def step(self, _propose: object) -> bool:
        self.steps.append(1)
        self.stop.touch()
        return True

    def test_foreground_resumes_after_previous_stop(self) -> None:
        self.stop.touch()
        watch(self.engine, self.stop)
        self.assertEqual(self.steps, [1])
        self.assertTrue(self.stop.exists())

    def test_background_obeys_stop_received_during_launch(self) -> None:
        child_args: list[str] = []
        running = iter([False, True])
        self.engine.running = lambda: next(running)

        def spawn(args: list[str], **_kwargs: object) -> SimpleNamespace:
            child_args.extend(args[3:])
            self.stop.touch()
            return SimpleNamespace(pid=1234)

        with (
            patch("self_improve.cli.subprocess.Popen", spawn),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            start(self.engine, self.stop)
        with patch("self_improve.cli.Engine", return_value=self.engine):
            self.assertEqual(main(child_args), 0)
        self.assertEqual(self.steps, [])
        self.assertTrue(self.stop.exists())


class LinuxReadinessTests(unittest.TestCase):
    def test_unavailable_isolation_leaves_no_state_and_never_asks_for_a_proposal(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = root / "trial"
        with (
            patch("sys.platform", "linux"),
            patch("self_improve.sandbox._BWRAP", root / "missing"),
            patch("self_improve.cli.host_proposer") as propose,
        ):
            for command in (["init", str(root)], ["start"], ["watch"], ["run"]):
                with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()) as out:
                    self.assertEqual(main(["--state", str(state), *command]), 1)
                    self.assertIn("beaverloop inspect", out.getvalue())
                    self.assertIn("bwrap", out.getvalue())
                    self.assertFalse(state.exists())
            propose.assert_not_called()

    def test_installed_but_unusable_backend_is_reported_before_initialization(self):
        with (
            patch("sys.platform", "linux"),
            patch("self_improve.sandbox.run_probe", side_effect=SandboxError("namespaces denied")),
            patch("self_improve.cli.Engine") as engine,
            contextlib.redirect_stderr(io.StringIO()) as out,
        ):
            self.assertEqual(main(["init", "."]), 1)
            self.assertIn("namespaces denied", out.getvalue())
            engine.assert_not_called()

    def test_diagnosis_and_stopping_do_not_require_a_working_backend(self):
        with (
            patch("sys.platform", "linux"),
            patch("self_improve.sandbox.run_probe", side_effect=AssertionError),
            patch("self_improve.cli.inspect_project", return_value={}),
            patch("self_improve.cli.Engine") as engine,
            patch("self_improve.cli.active_trial", return_value=engine.return_value),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["inspect", ".", "--json"]), 0)
            engine.return_value.status.return_value = {}
            self.assertEqual(main(["--state", "/trial", "status"]), 0)
            self.assertEqual(main(["--state", "/trial", "stop"]), 0)
            engine.return_value.directory.__truediv__.return_value.touch.assert_called_once()
