import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.cli import main, start, watch
from self_improve.engine import BusyError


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

    def test_legacy_watch_records_the_explicit_installation_after_a_busy_start(self) -> None:
        original = self.directory / "original"
        original.mkdir()
        state = {"repo": str(original), "settings": {"model": None}, "feedback": ["keep this"]}
        saves = []
        available = iter([False, True, True])

        @contextlib.contextmanager
        def controller(role="controller"):
            if role == "controller" and not next(available):
                raise BusyError("busy during startup")
            yield

        self.engine.load = lambda: state
        self.engine.controller = controller
        self.engine.save = lambda value: saves.append(dict(value))
        with contextlib.chdir(original), patch("self_improve.cli.time.sleep"):
            watch(self.engine, self.stop, installation="a" * 64)
        self.assertEqual(self.steps, [1])
        self.assertEqual(saves, [{**state, "controller_installation": "a" * 64}])
        self.assertEqual(state["feedback"], ["keep this"])

    def test_watch_keeps_a_binding_and_only_enrolls_from_the_original_project(self) -> None:
        original = self.directory / "original"
        original.mkdir()
        state = {"repo": str(original), "settings": {"model": None}}
        self.engine.load = lambda: state
        self.engine.save = lambda _: self.fail("unexpected state write")
        with contextlib.chdir(self.directory):
            watch(self.engine, self.stop, installation="a" * 64)
        self.assertNotIn("controller_installation", state)
        state["controller_installation"] = "b" * 64
        with contextlib.chdir(original):
            watch(self.engine, self.stop, installation="a" * 64)
        self.assertEqual(state["controller_installation"], "b" * 64)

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
            patch("self_improve.cli._controller_installation", return_value="a" * 64),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            start(self.engine, self.stop)
        self.assertIn("--start-installation", child_args)
        self.assertIn("a" * 64, child_args)
        with patch("self_improve.cli.Engine", return_value=self.engine):
            self.assertEqual(main(child_args), 0)
        self.assertEqual(self.steps, [])
        self.assertTrue(self.stop.exists())
