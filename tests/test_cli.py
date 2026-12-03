import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.cli import main, start, watch
from self_improve.engine import BusyError, now
from self_improve.sandbox import SandboxError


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

    def test_watcher_uses_the_host_and_model_selected_between_proposals(self) -> None:
        settings = {"model": "first-model", "host": "codex"}
        self.engine.load = lambda: {"settings": settings}
        selections = []

        class SelectedProposer:
            def __call__(self, *_):
                return {"summary": "", "files": {}}

        selected = SelectedProposer()

        def host_proposer(host, model):
            selections.append((host, model))
            return selected

        def step(propose):
            self.assertIs(propose, selected)
            propose({}, 30)
            if len(selections) == 1:
                settings["model"] = "next-model"
            elif len(selections) == 2:
                settings.update(host="pi", model="pi-model")
            else:
                self.stop.touch()
            return True

        self.engine.step = step
        with patch("self_improve.cli.host_proposer", host_proposer):
            watch(self.engine, self.stop)
        self.assertEqual(
            selections, [("codex", "first-model"), ("codex", "next-model"), ("pi", "pi-model")]
        )

    def test_pinned_trial_schedules_once_when_utc_day_changes(self) -> None:
        first_day, second_day = "2026-04-01", "2026-04-02"
        self.startup.write_text(json.dumps({"created": first_day + "T23:59:55+00:00"}))
        self.engine.load = lambda: {"settings": {"model": None}, "follow_head": False, "processed": []}
        events = []

        def queue(identifier, kind, _message, *, automatic=False):
            events.append((identifier, kind, automatic))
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
        self.assertEqual(events, [(f"_scheduled-{second_day}", "scheduled", True)])
        self.assertEqual(len(self.steps), 3)
        revision.assert_not_called()


class TrialReadinessTests(unittest.TestCase):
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

    def test_macos_detects_nested_sandbox_before_opening_or_advancing_a_trial(self):
        with (
            patch("sys.platform", "darwin"),
            patch("self_improve.sandbox.run_probe", side_effect=SandboxError(
                "sandbox-exec: sandbox_apply: Operation not permitted"
            )),
            patch("self_improve.cli.Engine", side_effect=AssertionError("opened trial before preflight")),
        ):
            for command in (["init", "."], ["run"], ["start"], ["watch"]):
                with self.subTest(command=command), contextlib.redirect_stderr(io.StringIO()) as out:
                    self.assertEqual(main(["--state", "/trial", *command]), 1)
                    self.assertIn("Cannot start an isolated macOS trial", out.getvalue())
                    self.assertIn("regular terminal", out.getvalue())
                    self.assertIn("Operation not permitted", out.getvalue())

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
            engine.return_value.load.return_value = {}
            self.assertEqual(main(["--state", "/trial", "status"]), 0)
            self.assertEqual(main(["--state", "/trial", "stop"]), 0)
            engine.return_value.directory.__truediv__.return_value.touch.assert_called_once()
