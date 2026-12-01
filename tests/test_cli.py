import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.cli import main, start, watch
from self_improve.engine import now


class WatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.stop = self.directory / "stop.requested"
        self.steps: list[int] = []
        self.startup = self.directory / "startup.json"
        self.startup.write_text(json.dumps({"created": now()}))
        self.engine = SimpleNamespace(
            directory=self.directory,
            inbox=self.directory,
            load=lambda: {"settings": {"model": None}, "processed": []},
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

    def test_pinned_trial_schedules_once_when_utc_day_changes(self) -> None:
        first_day, second_day = "2026-04-01", "2026-04-02"
        self.startup.write_text(json.dumps({"created": first_day + "T23:59:55+00:00"}))
        self.engine.load = lambda: {"settings": {"model": None}, "follow_head": False, "processed": []}
        events = []

        def queue(identifier, kind, _message):
            events.append((identifier, kind))
            (self.directory / f"{identifier}.json").touch()

        def step(_propose):
            self.steps.append(1)
            if len(self.steps) == 3:
                self.stop.touch()
            return True

        self.engine.signal = queue
        self.engine.step = step
        with (
            patch("self_improve.cli.now", side_effect=[first_day, second_day, second_day]),
            patch("self_improve.cli.time.monotonic", side_effect=range(100, 300, 20)),
            patch("self_improve.cli.observe_revision") as revision,
        ):
            watch(self.engine, self.stop)
        self.assertEqual(events, [(f"scheduled-{second_day}", "scheduled")])
        self.assertEqual(len(self.steps), 3)
        revision.assert_not_called()
