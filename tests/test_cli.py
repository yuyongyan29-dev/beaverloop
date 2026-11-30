import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.cli import main, start, watch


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
