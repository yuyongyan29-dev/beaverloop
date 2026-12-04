import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from self_improve.check_evidence import (
    covered_handoff_check,
    excerpt,
    probe_fingerprint,
    probe_text,
)
from self_improve.cli import _queue_daily_check, _remember_started_installation, main, start, watch
from self_improve.engine import Engine, now
from self_improve.local_budget import LocalAdmissionError, LocalBudgetError
from self_improve.maintenance_delivery import FILE as CLEANUP_RECEIPT
from self_improve.maintenance_feed import FILE as MAINTENANCE_RECEIPT
from self_improve.project import LoopError, git, write_json
from self_improve.revision_replay import _matches_reviewed_failure
from self_improve.sandbox import ProbeResult
from self_improve.updates import (
    _inherit_signals,
    _refresh,
    active_trial,
    daily_check_recorded,
    observe_revision,
    refresh_trial,
    restore_legacy_daily_feedback,
)


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = self.root / "original"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "value").write_text("base")
        (self.repo / "guard.py").write_text("# frozen verifier")
        self.base = self.commit("initial")
        config = self.root / "config.json"
        config.write_text(
            json.dumps(
                {
                    "goal": "Return fixed",
                    "allow": ["value"],
                    "max_calls_per_day": 5,
                    "checks": [
                        {
                            "id": "value",
                            "argv": ["python3", "guard.py"],
                            "stdout": "fixed",
                            "on": ["example"],
                        }
                    ],
                }
            )
        )
        self.engine = Engine(self.root / "trial")
        self.engine.initialize(self.repo, config, "HEAD")
        self.probes = []

        def verify(snapshot, check, settings):
            self.assertFalse((snapshot / ".git").exists())
            result = (snapshot / "value").read_text()
            self.probes.append(result)
            return ProbeResult(0, result, "")

        self.enterContext(patch.object(Engine, "check", side_effect=verify))

    def test_changed_tail_reopens_cooled_failure_without_losing_the_previous_diagnostic(self):
        shared_log = "The independent verification step completed.\n" * 110
        proposals = []

        def verify(snapshot, check, settings):
            if (snapshot / "value").read_text() == "fixed":
                return ProbeResult(0, "fixed", "")
            detail = (snapshot / "guard.py").read_text()
            return ProbeResult(1, shared_log + "Observed an incorrect value", shared_log + detail)

        def propose(context, _timeout):
            proposals.append(context)
            value = "fixed" if len(proposals) == 3 else "another invalid value"
            return {"summary": "Correct the value", "files": {"value": value}}

        with patch.object(Engine, "check", side_effect=verify):
            for event in ("first", "second", "unchanged"):
                self.engine.signal(event, "example", "Reproduce the failure.")
                while self.engine.step(propose):
                    pass
            self.assertEqual(len(proposals), 2)
            self.assertEqual(self.engine.load()["rounds"], [])

            (self.repo / "guard.py").write_text("A new verifier diagnosis after the same log prefix")
            revision = self.commit("Update the diagnosis without changing the editable source")
            child = observe_revision(self.engine)
            self.assertIsNotNone(child)
            child.signal("new-diagnosis", "example", "Reproduce the updated diagnosis.")
            while child.step(propose):
                pass
        with self.subTest("the next attempt receives both diagnostic tails"):
            self.assertIn("Observed an incorrect value", proposals[1]["previous_failure"])
            self.assertIn("# frozen verifier", proposals[1]["previous_failure"])
        with self.subTest("the new committed diagnosis can reopen the cooled candidate"):
            self.assertEqual(len(proposals), 3)
            self.assertIn("A new verifier diagnosis", proposals[2]["observed"])
            self.assertIsNone(proposals[2]["previous_failure"])
            self.assertEqual(child.status()["base"], revision)
            self.assertEqual(child.status()["check_evidence"]["value"]["outcome"], "passed")
            self.assertEqual((self.repo / "value").read_text(), "base")

    def test_short_failure_keeps_cooldown_from_older_saved_trials(self):
        source = hashlib.sha256(json.dumps({"value": "base"}, sort_keys=True).encode()).hexdigest()
        evidence = hashlib.sha256(b"exit 0\nstdout: base\nstderr: ").hexdigest()
        state = self.engine.load()
        state["failures"][f"value:{source}:{evidence}"] = 2
        self.engine.save(state)
        self.engine.signal("repeated", "example", "The same output still fails.")
        while self.engine.step(lambda *_: self.fail("The stored cooldown was reset.")):
            pass
        self.assertEqual(self.engine.status()["agent_calls_today"], 0)

    def test_watcher_only_locks_the_active_trial_after_multiple_revisions(self):
        visits = []

        def step(trial, _propose):
            visits.append((trial, [earlier.running() for earlier, _ in visits] + [trial.running()]))
            if len(visits) == 3:
                oldest = visits[0][0].worktree
                oldest.rename(oldest.with_name("archived-checkout"))
            if len(visits) == 4:
                (trial.directory / "stop.requested").touch()
            else:
                (self.repo / "value").write_text(f"revision-{len(visits)}")
                self.commit(f"advance {len(visits)}")
            return True

        with (
            patch.object(Engine, "step", step),
            patch("self_improve.cli.time.monotonic", side_effect=range(100, 400, 20)),
        ):
            watch(self.engine, self.engine.directory / "stop.requested")

        self.assertEqual(len({trial.directory for trial, _ in visits}), 4)
        self.assertEqual([locks for _, locks in visits], [[False] * i + [True] for i in range(4)])
        self.assertTrue(all(not trial.running() for trial, _ in visits))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_only_starting_from_source_can_replace_the_recorded_installation(self):
        state = self.engine.load()
        state["controller_installation"] = "a" * 64
        self.engine.save(state)
        with contextlib.chdir(self.engine.worktree):
            _remember_started_installation(self.engine, "b" * 64, replace=True)
        self.assertEqual(self.engine.load(), state)
        with contextlib.chdir(self.repo):
            _remember_started_installation(self.engine, "b" * 64, replace=True)
        self.assertEqual(self.engine.load(), {**state, "controller_installation": "b" * 64})
        self.assertTrue((self.engine.inbox / "startup.json").is_file())

    def test_start_detects_a_watcher_that_immediately_moves_to_the_successor(self):
        (self.repo / "value").write_text("new")
        self.commit("advance")
        stop = self.engine.directory / "stop.requested"

        def spawn(*_args, **_kwargs):
            successor = observe_revision(self.engine)
            self.enterContext(successor.controller("watcher"))
            return process

        output = io.StringIO()
        with (
            patch("self_improve.cli.subprocess") as subprocess,
            contextlib.redirect_stdout(output),
        ):
            process = subprocess.Popen.return_value
            process.pid = 123
            process.poll.return_value = 1
            subprocess.Popen.side_effect = spawn
            start(self.engine, stop)
        self.assertIn("Controller started (PID 123).", output.getvalue())

    def test_stop_during_an_intermediate_handoff_reaches_the_next_worktree(self):
        (self.repo / "value").write_text("second")
        self.commit("second")
        second = observe_revision(self.engine)
        (self.repo / "value").write_text("third")
        third_sha = self.commit("third")
        visited = []

        def request_during_handoff(*args, **kwargs):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["--state", str(self.engine.directory), "stop"]), 0)
            return _refresh(*args, **kwargs)

        def step(trial, _propose):
            visited.append(trial.directory)
            (trial.directory / "stop.requested").touch()
            return True

        with (
            patch("self_improve.updates._refresh", side_effect=request_during_handoff),
            patch.object(Engine, "step", step),
            patch("self_improve.cli.time.monotonic", side_effect=range(100, 400, 20)),
        ):
            watch(self.engine, self.engine.directory / "stop.requested")
        successor = active_trial(second)
        self.assertEqual(successor.load()["base"], third_sha)
        self.assertEqual(visited, [])
        self.assertTrue((successor.directory / "stop.requested").is_file())
        self.assertFalse(successor.running())

    def test_stop_follows_a_handoff_completed_after_the_cli_selects_a_trial(self):
        (self.repo / "value").write_text("second")
        second_sha = self.commit("second")

        def advance_after_selecting(engine):
            selected = active_trial(engine)
            observe_revision(selected)
            return selected

        with (
            patch("self_improve.cli.active_trial", side_effect=advance_after_selecting),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--state", str(self.engine.directory), "stop"]), 0)
        successor = active_trial(self.engine)
        self.assertEqual(successor.load()["base"], second_sha)
        self.assertTrue((successor.directory / "stop.requested").is_file())
        self.assertFalse((self.engine.directory / "stop.requested").exists())

    def test_first_proposal_after_handoff_receives_prior_verified_decisions_offline(self):
        decision = {
            "pr": 7, "head": self.base, "decision": "merge", "lesson_id": "merge-reviewed-head",
            "outcome": "merged", "checks_at_decision": "verified", "missing_checks": [],
            "missing_receipts": [], "source": "https://github.com/yuyongyan29-dev/beaverloop/pull/7",
        }
        receipt = {
            "schema": 1,
            "signal": "github-maintenance-42-1",
            "scan_coverage": None,
            "source_revision": self.base,
            "decisions": [decision],
        }
        (self.engine.directory / MAINTENANCE_RECEIPT).write_text(json.dumps(receipt))
        (self.repo / "note").write_text("change the observed source revision")
        self.commit("advance")
        successor = observe_revision(self.engine)
        self.assertIsNotNone(successor)
        self.assertEqual(
            json.loads((successor.directory / MAINTENANCE_RECEIPT).read_text()), receipt
        )
        successor.signal("sample", "example", "Check the value")
        seen = []

        def propose(context, timeout):
            seen.append(context["repository_decisions"])
            return {"summary": "Fix the value", "files": {"value": "fixed"}}

        for _ in successor.events(successor.load()):
            successor.step(propose)
        self.assertEqual(seen, [[decision]])

    def test_first_proposal_after_handoff_marks_cleanup_evidence_as_inherited(self):
        repository = "https://github.com/yuyongyan29-dev/beaverloop"
        evidence = {
            "status_at_delivery": "delivered",
            "pr": 43,
            "base": self.base,
            "branch": f"maintenance/cleanup-{self.base[:12]}-123456789abc",
            "source": f"{repository}/pull/43",
            "delivered_head": "a" * 40,
            "current_head": "b" * 40,
            "current_state": "open",
            "run": f"{repository}/actions/runs/42/attempts/1",
        }
        saved = {
            "signal": "github-maintenance-42-1",
            "receipt": {
                "status": "open",
                "base": self.base,
                "pr": evidence["source"],
                "head": evidence["delivered_head"],
            },
            "evidence": evidence,
        }
        (self.engine.directory / CLEANUP_RECEIPT).write_text(json.dumps(saved))
        (self.engine.directory / MAINTENANCE_RECEIPT).write_text(json.dumps({
            "schema": 1,
            "signal": saved["signal"],
            "source_revision": self.base,
            "decisions": [],
        }))
        (self.repo / "note").write_text("advance the source revision")
        self.commit("advance")
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        child.signal("sample", "example", "Check the value")
        seen = []

        def propose(context, timeout):
            seen.append(context["repository_cleanup"])
            return {"summary": "Fix the value", "files": {"value": "fixed"}}

        while child.step(propose):
            pass
        self.assertEqual(seen, [{**evidence, "inherited": True}])
        self.assertEqual(json.loads((self.engine.directory / CLEANUP_RECEIPT).read_text()), saved)

    def commit(self, message):
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            message,
        )
        return git(self.repo, "rev-parse", "HEAD").strip()

    def test_custom_focus_survives_a_committed_source_handoff(self):
        settings = self.engine.load()["settings"]
        config = self.root / "focus.json"
        config.write_text(json.dumps(settings))
        engine = Engine(self.root / "focused")
        engine.initialize(self.repo, config, "HEAD", focus="database")
        (self.repo / "note").write_text("A new source revision")
        self.commit("next")
        child = refresh_trial(engine, self.root / "child")
        self.assertEqual(child.status()["focus"], "database")
        self.assertEqual(child.load()["settings"], settings)

    def test_start_saves_the_requested_goal_before_launch(self):
        trial = self.root / "new-trial"
        goal = "Return the original file on a retry."

        def launch(engine, *_):
            self.assertEqual(engine.status()["goal"], goal)

        with (
            contextlib.chdir(self.repo),
            patch("self_improve.cli.default_state", return_value=trial),
            patch("self_improve.cli.start", side_effect=launch) as start,
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(["start", "--goal", " "]), 1)
            self.assertFalse(trial.exists())
            self.assertIn("Give a nonempty trial goal.", error.getvalue())
            self.assertEqual(main(["start", "--goal", goal]), 0)
            self.assertEqual(main(["start", "--goal", "Replace the file"]), 1)
            self.assertIn("configure --goal", error.getvalue())
            self.assertEqual(main(["status", "--summary"]), 0)
            self.assertIn(f"Goal: {goal}", output.getvalue())
        start.assert_called_once()

    def test_start_from_committed_entry_uses_its_checkout_and_scope(self):
        entry = self.repo / "task.py"
        entry.write_text("def reply():\n    return 'one'\n")
        (self.repo / "test_task.py").write_text(
            "import unittest\nfrom task import reply\n\n"
            "class ReplyTest(unittest.TestCase):\n"
            "    def test_reply(self):\n"
            "        self.assertEqual(reply(), 'one')\n"
        )
        base = self.commit("Add a committed entry and its offline test")
        goal = "Return one response for a repeated request."
        with (
            contextlib.chdir(self.root),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "default-state")}),
            patch("self_improve.cli.start") as launch,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(["start", str(entry), "--goal", goal, "--focus", "backend"]), 0)
            trial = launch.call_args.args[0]
            self.assertIn(str(self.repo), output.getvalue())
            self.assertEqual(main(["--state", str(trial.directory), "status"]), 0)
            with contextlib.chdir(self.repo):
                self.assertEqual(main(["status", "--summary"]), 0)
        launch.assert_called_once()
        state = trial.load()
        self.assertEqual(state["base"], base)
        self.assertEqual(state["repo"], str(self.repo))
        self.assertEqual(state["selected_entry"], "task.py")
        self.assertEqual(state["settings"]["allow"], ["task.py"])
        self.assertEqual(state["settings"]["goal"], goal)
        self.assertEqual(state["focus"], "backend")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_start_with_named_state_refuses_a_different_entry_or_checkout(self):
        named = self.root / "named"
        other = self.root / "other"
        git(self.root, "clone", "--quiet", str(self.repo), str(other))
        launch_args = ["--state", str(named), "start"]
        with (
            contextlib.chdir(self.root),
            patch("self_improve.cli.start") as launch,
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(main(launch_args), 1)
            self.assertIn("has not been initialized", error.getvalue())
            self.assertFalse(named.exists())
            self.assertEqual(main([*launch_args, str(self.repo / "value")]), 0)
            self.assertIn("Inspection-only trial:", output.getvalue())
            self.assertIn("configure --add-check <file>", output.getvalue())
            before = (named / "state.json").read_bytes()
            self.assertEqual(main([*launch_args, str(self.repo / "guard.py")]), 1)
            self.assertIn("different entry", error.getvalue())
            guard = self.repo / "guard.py"
            guard.unlink()
            guard.mkdir()
            error.truncate(0)
            error.seek(0)
            self.assertEqual(main([*launch_args, str(guard)]), 1)
            self.assertIn("different entry", error.getvalue())
            new_entry = self.repo / "new.py"
            new_entry.write_text("enabled = True\n", encoding="utf-8")
            self.commit("Add a different committed entry")
            new_entry.unlink()
            new_entry.mkdir()
            error.truncate(0)
            error.seek(0)
            self.assertEqual(main([*launch_args, str(new_entry)]), 1)
            self.assertIn("different entry", error.getvalue())
            self.assertEqual(main([*launch_args, str(other / "value")]), 1)
            self.assertIn("different checkout", error.getvalue())
        launch.assert_called_once()
        self.assertEqual((named / "state.json").read_bytes(), before)

    def test_goal_survives_handoff_when_checks_become_available(self):
        engine = Engine(self.root / "initial-inspection")
        goal = "Return one response for a repeated request."
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                main(["--state", str(engine.directory), "init", str(self.repo), "--goal", goal]), 0
            )
        self.assertTrue(engine.status()["inspection_only"])
        (self.repo / "task.py").write_text("def reply():\n    return 'one'\n")
        (self.repo / "test_task.py").write_text(
            "import unittest\nfrom task import reply\n\n"
            "class ReplyTest(unittest.TestCase):\n"
            "    def test_reply(self):\n        self.assertEqual(reply(), 'one')\n"
        )
        self.commit("Add an offline check")
        child = refresh_trial(engine, self.root / "after-inspection")
        self.assertFalse(child.status()["inspection_only"])
        self.assertEqual(child.status()["goal"], goal)

    def test_inspection_holds_feedback_until_a_committed_check_can_use_it(self):
        engine = Engine(self.root / "waiting-for-checks")
        engine.initialize(self.repo, None, "HEAD", goal="Reply once to retries.")
        engine.signal("retry-report", "feedback", "The same retry produced two replies.")
        waiting = Engine(engine.directory)
        self.assertFalse(waiting.step(lambda *_: self.fail("unexpected proposal")))
        initial = waiting.status()
        self.assertEqual((initial["pending_signals"], initial["last_processed_signal"]), (2, None))
        self.assertEqual(initial["agent_calls_today"], 0)
        original = next(event for event in waiting.events(waiting.load()) if event["id"] == "retry-report")
        self.assertFalse(waiting.step(lambda *_: self.fail("unexpected repeat proposal")))
        self.assertEqual(waiting.status(), initial)

        # Older installations saved the skipped inbox IDs as if checks had run.
        legacy = waiting.load()
        legacy["processed"] = ["startup", "retry-report"]
        waiting.save(legacy)
        self.assertEqual(waiting.status()["pending_signals"], 2)
        self.assertIsNone(waiting.status()["last_processed_signal"])
        (self.repo / "note").write_text("A new revision still lacks checks.")
        self.commit("Advance without a runnable check")
        waiting = observe_revision(waiting)
        self.assertIsNotNone(waiting)
        self.assertFalse(waiting.step(lambda *_: self.fail("unexpected proposal on later revision")))
        with patch("self_improve.cli.now", return_value="2099-01-01T00:01:00+00:00"):
            _queue_daily_check(waiting)
        self.assertEqual({event["id"] for event in waiting.events(waiting.load())},
                         {"retry-report", "startup"})
        # Only a successor could have received a generated event in older releases.
        waiting_base = waiting.load()["base"]
        generated_id = f"revision-{waiting_base}"
        (waiting.inbox / f"{generated_id}.json").write_text(json.dumps({
            "id": generated_id, "kind": "revision", "created": now(),
            "message": f"Inspect committed source {waiting_base} in its own worktree.",
        }))

        (self.repo / "task.py").write_text("def reply():\n    return 'two'\n")
        (self.repo / "test_task.py").write_text(
            "import unittest\nfrom task import reply\n\n"
            "class ReplyTest(unittest.TestCase):\n"
            "    def test_reply(self):\n        self.assertEqual(reply(), 'one')\n"
        )
        self.commit("Add the retry contract")
        ready = observe_revision(waiting)
        self.assertIsNotNone(ready)
        self.assertFalse(ready.status()["inspection_only"])
        self.assertFalse((ready.inbox / f"{generated_id}.json").exists())
        seen = []

        def verify(snapshot, check, settings):
            result = (snapshot / "task.py").read_text()
            if "'one'" in result:
                return ProbeResult(0, "PASS\n", "")
            return ProbeResult(1, "FAIL duplicate reply\n", "")

        def propose(context, timeout):
            seen.append(context["signal"])
            return {"summary": "Reply once", "files": {"task.py": "def reply():\n    return 'one'\n"}}

        with patch.object(Engine, "check", side_effect=verify):
            while ready.step(propose):
                pass
        self.assertEqual(seen, [original])
        self.assertEqual(ready.status()["rounds"][0]["event"], "retry-report")
        self.assertEqual(ready.status()["pending_signals"], 0)
        self.assertFalse(ready.signal("retry-report", "feedback", "Duplicate delivery"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_first_project_config_resumes_queued_feedback_on_the_same_worktree(self):
        trial = Engine(self.root / "project-without-checks")
        trial.initialize(self.repo, None, "HEAD", goal="Return fixed once.", focus="backend")
        trial.configure(None, 5, 2, host="pi", model="next-model")
        trial.signal("original-feedback", "reported", "Return the corrected value.")
        initial = trial.load()
        original = next(event for event in trial.events(initial) if event["id"] == "original-feedback")
        state = ["--state", str(trial.directory)]
        config = self.root / "initial-verification.json"
        settings = {
            "goal": "Default project goal",
            "allow": ["val*"],
            "checks": [
                {"id": "value", "argv": ["python3", "guard.py"], "stdout": "fixed",
                 "on": ["reported"], "edit_paths": ["value"]},
                {"id": "read-only-guard", "argv": ["python3", "guard.py"], "stdout": "fixed",
                 "on": ["regression"], "edit_paths": ["guard.py"]},
            ],
        }
        args = [*state, "configure", "--initial-config", str(config)]
        pristine = trial.state_path.read_bytes()
        invalid_scopes = (
            {**settings, "allow": [str(self.repo / "value")]},
            {**settings, "allow": ["../value"]},
            {**settings, "checks": [{**settings["checks"][0], "edit_paths": ["../value"]}]},
        )
        for invalid in invalid_scopes:
            with self.subTest(scope=invalid):
                config.write_text(json.dumps(invalid))
                with contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(main(args), 1)
                self.assertIn("Invalid project path", error.getvalue())
                self.assertEqual(trial.state_path.read_bytes(), pristine)

        config.write_text(json.dumps({
            **settings, "checks": [{**settings["checks"][0], "edit_paths": ["other"]}],
        }))
        with contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(args), 1)
        self.assertIn("No check can edit an approved path", error.getvalue())
        self.assertEqual(trial.state_path.read_bytes(), pristine)

        config.write_text(json.dumps(settings))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
        configured = trial.load()
        self.assertEqual(configured["base"], initial["base"])
        self.assertFalse(configured["inspection_only"])
        self.assertFalse(configured["auto_discovery"])
        self.assertEqual(configured["settings"]["goal"], "Return fixed once.")
        self.assertEqual(configured["settings"]["host"], "pi")
        self.assertEqual(configured["settings"]["model"], "next-model")
        self.assertEqual(configured["settings"]["max_calls_per_day"], 5)
        self.assertEqual(configured["settings"]["max_pending"], 2)

        frozen = trial.state_path.read_bytes()
        config.write_text(json.dumps({**settings, "allow": ["guard.py"]}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(args), 1)
        self.assertEqual(trial.state_path.read_bytes(), frozen)

        proposals = []
        def propose(context, _timeout):
            proposals.append(context["signal"])
            self.assertEqual(list(context["sources"]), ["value"])
            return {"summary": "Return the corrected value", "files": {"value": "fixed"}}

        trial = Engine(trial.directory)
        while trial.step(propose):
            pass
        self.assertEqual(proposals, [original])
        self.assertEqual(trial.status()["rounds"][0]["verified_checks"], ["value"])
        self.assertEqual((trial.worktree / "value").read_text(), "fixed")
        self.assertEqual((self.repo / "value").read_text(), "base")

        trial.review(1, None)
        (self.repo / "value").write_text("fixed")
        revision = self.commit("Adopt the verified value")
        successor = refresh_trial(trial, self.root / "project-successor")
        self.assertEqual(successor.load()["base"], revision)
        self.assertEqual(successor.load()["settings"]["allow"], ["val*"])
        self.assertEqual(successor.load()["settings"]["checks"], configured["settings"]["checks"])

    def test_first_project_config_cannot_replace_a_selected_entry_or_partially_save(self):
        trial = Engine(self.root / "single-entry-inspection")
        trial.initialize(self.repo / "guard.py", None, "HEAD")
        whole = Engine(self.root / "whole-project-inspection")
        whole.initialize(self.repo, None, "HEAD")
        config = self.root / "initial-verification.json"
        configs = (
            (trial, {"goal": "Broaden scope", "allow": ["value"], "checks": [
                {"id": "value", "argv": ["python3", "guard.py"], "stdout": "fixed"},
            ]}),
            (whole, {"goal": "Invalid check", "allow": ["value"], "checks": []}),
        )
        for target, settings in configs:
            with self.subTest(target=target.directory):
                config.write_text(json.dumps(settings))
                before = target.state_path.read_bytes()
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main([
                        "--state", str(target.directory), "configure", "--initial-config", str(config),
                    ]), 1)
                self.assertEqual(target.state_path.read_bytes(), before)

    def test_first_project_config_can_explicitly_authorize_a_planned_file(self):
        (self.repo / "binary.bin").write_bytes(b"\xff")
        (self.repo / "large.txt").write_text("a" * 250_001)
        self.commit("Include files outside the supported source limits")
        trial = Engine(self.root / "project-with-planned-file")
        trial.initialize(self.repo, None, "HEAD")
        config = self.root / "planned-file.json"
        check = {"id": "report", "argv": ["python3", "guard.py"], "stdout": "fixed"}
        saved = trial.state_path.read_bytes()
        invalid = (
            ("value/report.txt", "Cannot create source file"),
            ("binary.bin", "Cannot read the allowed sources for check 'report'"),
            ("large.txt", "Cannot read the allowed sources for check 'report'"),
        )
        for target, message in invalid:
            with self.subTest(target=target):
                config.write_text(json.dumps({
                    "goal": "Create the requested report.",
                    "allow": [target],
                    "checks": [{**check, "edit_paths": [target]}],
                }))
                with self.assertRaisesRegex(LoopError, message):
                    trial.configure_initial_checks(config)
                self.assertEqual(trial.state_path.read_bytes(), saved)
        valid = {**check, "edit_paths": ["value"]}
        mixed_scopes = (
            ("binary.bin", "check 'invalid'"),
            ("value/report.txt", "Cannot create source file"),
        )
        for target, message in mixed_scopes:
            blocked = {**check, "id": "invalid", "edit_paths": [target]}
            for checks in ([valid, blocked], [blocked, valid]):
                with self.subTest(target=target, first=checks[0]["id"]):
                    config.write_text(json.dumps({
                        "goal": "Create the requested report.",
                        "allow": [target, "value"],
                        "checks": checks,
                    }))
                    with self.assertRaisesRegex(LoopError, message):
                        trial.configure_initial_checks(config)
                    self.assertEqual(trial.state_path.read_bytes(), saved)

        config.write_text(json.dumps({
            "goal": "Create the requested report.",
            "allow": ["generated/*"],
            "checks": [{**check, "edit_paths": ["generated/report.txt"]}],
        }))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "--state", str(trial.directory), "configure", "--initial-config", str(config),
            ]), 0)
        self.assertFalse(trial.load()["inspection_only"])
        self.assertFalse((trial.worktree / "generated/report.txt").exists())

    def test_first_project_config_accepts_an_escaped_new_route_path(self):
        trial = Engine(self.root / "project-with-planned-route")
        trial.initialize(self.repo, None, "HEAD")
        config = self.root / "planned-route.json"
        route = "app/[id]/page.tsx"
        pattern = "app/[[]id]/page.tsx"
        config.write_text(json.dumps({
            "goal": "Create the planned project route.",
            "allow": [pattern],
            "checks": [{"id": "route", "argv": ["python3", "guard.py"],
                        "stdout": "PASS", "edit_paths": [pattern]}],
        }))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main([
                "--state", str(trial.directory), "configure", "--initial-config", str(config),
            ]), 0)

        source = "export default function Page() { return 'A route'; }\n"

        def verify(snapshot, _check, _settings):
            path = snapshot / route
            if path.is_file() and path.read_text() == source:
                return ProbeResult(0, "PASS", "")
            return ProbeResult(1, "FAIL route is missing", "")

        with patch.object(Engine, "check", side_effect=verify):
            while trial.step(lambda *_: {"summary": "Create route", "files": {route: source}}):
                pass
        self.assertEqual((trial.worktree / route).read_text(), source)
        self.assertFalse((self.repo / route).exists())

    def test_first_selected_entry_check_rejects_unusable_scope_before_freezing(self):
        source = self.repo / "selected.py"
        source.write_text("def answer(): return 41\n")
        self.commit("Add an entry without discoverable tests")
        trial = Engine(self.root / "selected-with-feedback")
        trial.initialize(source, None, "HEAD")
        trial.signal("wrong-answer", "feedback", "An answer should be 42.")
        self.assertTrue(trial.status()["inspection_only"])
        original = trial.state_path.read_bytes()
        signals = list(trial.events(trial.load()))
        config = self.root / "first-selected-check.json"
        command = ["--state", str(trial.directory), "configure", "--add-check", str(config)]
        check = {"id": "answer", "argv": ["python3", "guard.py"],
                 "stdout": "fixed", "on": ["feedback"]}
        invalid = (
            ({**check, "edit_paths": ["value"]}, "No check can edit an approved path"),
            ({**check, "edit_paths": ["../selected.py"]}, "Invalid project path"),
            ({**check, "edit_paths": ["selected.py", "../selected.py"]}, "Invalid project path"),
            ({**check, "argv": ["python3", "selected.py"]}, "No check can edit an approved path"),
        )
        for body, reason in invalid:
            with self.subTest(body=body):
                config.write_text(json.dumps(body))
                with contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(main(command), 1)
                self.assertEqual(trial.state_path.read_bytes(), original)
                self.assertEqual(list(trial.events(trial.load())), signals)
                self.assertIn(reason, error.getvalue())

        config.write_text(json.dumps({**check, "edit_paths": ["selected.py", "value"]}))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(command), 0)
        self.assertFalse(trial.status()["inspection_only"])
        self.assertEqual(trial.load()["settings"]["allow"], ["selected.py"])
        self.assertEqual(list(trial.events(trial.load())), signals)
        self.assertEqual(source.read_text(), "def answer(): return 41\n")

    def test_first_check_resumes_the_same_selected_entry_and_survives_revisions(self):
        entry = "entry[old].py"
        source = self.repo / entry
        source.write_text("def reply():\n    return 'twice'\n")
        self.commit("Add the entry without an automatic check")
        trial = Engine(self.root / "entry-with-signal")
        trial.initialize(source, None, "HEAD", goal="Reply exactly once.", focus="backend")
        trial.signal("retry-report", "feedback", "A retry returns two replies.")
        original = next(event for event in trial.events(trial.load()) if event["id"] == "retry-report")
        reason = trial.status()["inspection_only"]
        self.assertTrue(reason)
        summary_args = ["--state", str(trial.directory), "status", "--summary"]
        self.assertEqual(self.project_command(*summary_args).count(reason), 1)
        self.assertFalse(trial.step(lambda *_: self.fail("inspection started a proposal")))
        waiting_summary = self.project_command(*summary_args)
        self.assertEqual(waiting_summary.count(reason), 1)
        self.assertIn("Signals stay queued until checks are available.", waiting_summary)
        self.assertIn("Pending signals: 2.", waiting_summary)
        legacy = trial.load()
        legacy["processed"] = ["startup", "retry-report"]
        trial.save(legacy)
        directory = trial.directory
        check = self.root / "entry-check.json"
        check.write_text(json.dumps({
            "id": "reply-once",
            "argv": ["python3", "-I", "-B", "-c",
                     f"import runpy; assert runpy.run_path({entry!r})['reply']() == 'once'; print('PASS')"],
            "stdout": "PASS\n",
            "on": ["startup", "feedback"],
        }))

        diagnostic = Engine(self.root / "whole-project-diagnosis")
        diagnostic.initialize(self.repo, None, "HEAD")
        with self.assertRaisesRegex(LoopError, "approved edit scope"):
            diagnostic.add_check(check)
        self.assertTrue(diagnostic.status()["inspection_only"])
        self.assertEqual(diagnostic.load()["settings"]["allow"], [])

        args = ["--state", str(directory), "configure", "--add-check", str(check)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
        self.assertFalse(trial.status()["inspection_only"])
        self.assertNotIn(reason, self.project_command(*summary_args))
        self.assertEqual(trial.status()["goal"], "Reply exactly once.")
        self.assertEqual(trial.status()["focus"], "backend")
        self.assertEqual(trial.status()["pending_signals"], 2)
        self.assertEqual(trial.load()["settings"]["allow"], ["entry[[]old].py"])
        seen = []
        fixed = "def reply():\n    return 'once'\n"

        def verify(snapshot, contract, settings):
            self.assertEqual(contract["id"], "reply-once")
            return (ProbeResult(0, "PASS\n", "") if (snapshot / entry).read_text() == fixed
                    else ProbeResult(1, "FAIL two replies\n", ""))

        def propose(context, timeout):
            seen.append(context["signal"])
            self.assertEqual(list(context["sources"]), [entry])
            return {"summary": "Reply once", "files": {entry: fixed}}

        with patch.object(Engine, "check", side_effect=verify):
            while trial.step(propose):
                pass
        self.assertEqual(seen, [original], trial.status()["latest_attempts"])
        self.assertEqual(trial.status()["rounds"][0]["verified_checks"], ["reply-once"])
        self.assertEqual(trial.status()["pending_signals"], 0)
        self.assertEqual(trial.status()["state_directory"], str(directory))
        self.assertNotEqual(source.read_text(), fixed)
        trial.review(1, None)

        source.unlink()
        self.commit("Retire the selected entry")
        with patch.object(Engine, "check", side_effect=AssertionError("no check without the entry")):
            retired = observe_revision(trial)
        self.assertIsNotNone(retired)
        self.assertIn("not a regular file", retired.status()["inspection_only"])
        with self.assertRaisesRegex(LoopError, "not a regular file"):
            retired.add_check(check)
        retired.signal("check-after-restore", "feedback", "Verify the restored entry.")

        source.write_text(fixed)
        self.commit("Restore the selected entry")
        with patch.object(Engine, "check", side_effect=verify):
            restored = observe_revision(retired)
            self.assertIsNotNone(restored)
            self.assertFalse(restored.status()["inspection_only"])
            self.assertEqual(restored.load()["settings"]["allow"], ["entry[[]old].py"])
            self.assertEqual(restored.status()["goal"], "Reply exactly once.")
            while restored.step(lambda *_: self.fail("no proposal on a healthy restored entry")):
                pass
        self.assertEqual(restored.status()["check_evidence"]["reply-once"]["outcome"], "passed")
        self.assertEqual(restored.status()["pending_signals"], 0)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_inspection_handoff_preserves_feedback_using_either_revision_number(self):
        engine = Engine(self.root / "feedback-ready")
        engine.initialize(self.repo, None, "HEAD")
        self.assertTrue(engine.status()["inspection_only"])
        original = engine.load()["base"]
        earlier = f"revision-{original}"
        (self.repo / "task.py").write_text("def reply():\n    return 'one'\n")
        (self.repo / "test_task.py").write_text(
            "import unittest\nfrom task import reply\n\n"
            "class ReplyTest(unittest.TestCase):\n"
            "    def test_reply(self):\n"
            "        self.assertEqual(reply(), 'one')\n"
        )
        revision = self.commit("Add the retry check")
        later = f"revision-{revision}"
        def signal(event_id, kind, message):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main([
                    "--state", str(engine.directory), "signal", event_id, kind, message,
                ]), 0)
            return output.getvalue().strip()

        description = f"Inspect committed source {original} in its own worktree."
        self.assertEqual(signal(earlier, "revision", description), "Signal queued.")
        old_file = engine.inbox / f"{earlier}.json"
        old_signal = json.loads(old_file.read_bytes())
        self.assertIs(old_signal.pop("automatic"), False)
        write_json(old_file, old_signal)
        today = now()
        daily_id = f"scheduled-{today[:10]}"
        self.assertEqual(signal(daily_id, "feedback", "Feedback received on the day of upgrade"), "Signal queued.")
        legacy_state = engine.load()
        legacy_state["processed"].append(daily_id)
        for day in ("2025-01-01", "2025-01-02"):
            generated = f"scheduled-{day}"
            write_json(engine.inbox / f"{generated}.json", {
                "id": generated,
                "kind": "scheduled",
                "message": "Recheck the project's daily offline checks.",
                "created": f"{day}T12:00:00+00:00",
            })
            legacy_state["processed"].append(generated)
        engine.save(legacy_state)
        with patch("self_improve.updates.now", return_value=today):
            child = observe_revision(engine)
        self.assertIsNotNone(child)
        self.assertFalse(child.status()["inspection_only"])
        with self.subTest("before handoff"):
            filename = f"{earlier}.json"
            self.assertEqual((child.inbox / filename).read_bytes(), (engine.inbox / filename).read_bytes())
        with self.subTest("after handoff"):
            self.assertEqual(signal(later, "feedback", "Keep this"), "Signal queued.")
            self.assertEqual(signal(later, "feedback", "Replay"), "Signal already recorded.")
        events = {event["id"]: event["kind"] for event in child.events(child.load())}
        self.assertEqual(events[daily_id], "feedback")
        self.assertEqual(events[later], "feedback")
        self.assertEqual(events[f"_{later}"], "revision")
        self.assertNotIn("scheduled", events.values())

    def test_init_keeps_the_committed_file_scope_when_the_live_entry_is_a_directory(self):
        entry = self.repo / "account.html"
        html = '<a href="#summary">Summary</a><h2 id="summary">Summary</h2>'
        entry.write_text(html)
        (self.repo / "index.html").write_text(html)
        self.commit("Add two distinct entries")
        entry.unlink()
        entry.mkdir()

        trial = Engine(self.root / "selected-trial")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--state", str(trial.directory), "init", str(entry)]), 0)
        state = trial.load()
        self.assertEqual(state["selected_entry"], entry.name)
        self.assertEqual(state["settings"]["allow"], [entry.name])
        self.assertTrue(state["settings"]["checks"])
        self.assertTrue(entry.is_dir())

    def test_selected_entry_never_expands_to_the_whole_repo_when_removed_then_restored(self):
        entry = "docs/account/settings.html"
        path = self.repo / entry
        path.parent.mkdir(parents=True)
        html = '<a href="#summary">Summary</a><h2 id="summary">Summary</h2>'
        (self.repo / "index.html").write_text(html)
        path.write_text(html)
        self.commit("Add two separate HTML entries")
        trial = Engine(self.root / "entry-trial")
        trial.initialize(path, None, "HEAD")
        starting_scope = trial.load()["settings"]["allow"]
        starting_id = trial.load()["settings"]["checks"][0]["id"]
        self.assertEqual(starting_scope, [entry])

        today = "2099-01-01T12:00:00+00:00"
        scheduled = "_scheduled-2099-01-01"
        self.enterContext(patch("self_improve.cli.now", return_value=today))
        self.enterContext(patch("self_improve.updates.now", return_value=today))
        self.enterContext(patch.object(Engine, "check", return_value=ProbeResult(0, "PASS\n", "")))
        _queue_daily_check(trial)
        while trial.step(lambda *_: self.fail("The passing check needs no proposal.")):
            pass
        self.assertIn(scheduled, trial.load()["processed"])

        path.unlink()
        self.commit("Retire the selected entry")
        retired = observe_revision(trial)
        self.assertIsNotNone(retired)
        self.assertEqual(retired.status()["selected_entry"], entry)
        self.assertIn("not a regular file", retired.status()["inspection_only"])
        self.assertEqual(retired.load()["settings"]["allow"], [])
        self.assertFalse(retired.step(lambda *_: self.fail("Inspection only cannot make a proposal.")))

        path.write_text(html)
        self.commit("Restore the same entry")
        restored = observe_revision(retired)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.status()["selected_entry"], entry)
        self.assertFalse(restored.status()["inspection_only"])
        self.assertEqual(restored.load()["settings"]["allow"], starting_scope)
        self.assertEqual([check["id"] for check in restored.load()["settings"]["checks"]], [starting_id])
        _queue_daily_check(restored)
        self.assertIn(scheduled, restored.load()["processed"])
        self.assertNotIn(scheduled, [event["id"] for event in restored.events(restored.load())])


    def test_discovered_successor_keeps_explicitly_added_checks(self):
        check_file = self.root / "additional.json"
        check_file.write_text(
            json.dumps(
                {
                    "id": "extra",
                    "argv": ["python3", "guard.py"],
                    "stdout": "base",
                }
            )
        )
        self.engine.add_check(check_file)
        old = self.engine.load()
        old["auto_discovery"] = True
        self.engine.save(old)
        (self.repo / "note").write_text("A new source revision")
        self.commit("next")
        discovery = {**old["settings"], "checks": old["settings"]["checks"][:1]}
        with patch("self_improve.engine.discover_config", return_value=discovery):
            child = refresh_trial(self.engine, self.root / "child")
        new = child.load()
        self.assertEqual(new["settings"]["checks"], old["settings"]["checks"])
        self.assertEqual(new["appended_checks"], ["extra"])
        self.assertEqual(new["contract_sha256"], old["contract_sha256"])

    def previous_round(self, status="reviewed"):
        state = self.engine.load()
        state["rounds"].append(
            {
                "number": 1,
                "check": "value",
                "event": "startup",
                "summary": "fixed output",
                "before": probe_text(ProbeResult(0, "base", "")),
                "verified_checks": ["value"],
                "status": status,
                "changes": [{"path": "value", "before": "base", "after": "fixed"}],
            }
        )
        if status in {"reviewed", "pending"}:
            (self.engine.worktree / "value").write_text("fixed")
        state["calls_today"] = 5
        state["budget_day"] = now()[:10]
        state["feedback"] = ["Keep the original output format."]
        state["failures"] = {"historical-failure": 2}
        self.engine.save(state)

    def test_observation_transfers_to_committed_snapshot_once_with_existing_limits(self):
        self.assertIsNone(observe_revision(self.engine))
        self.previous_round()
        original = self.engine.load()
        original["controller_installation"] = "a" * 64
        self.engine.save(original)
        self.engine.signal("entered", "example", "Actual feedback")
        (self.repo / "value").write_text("fixed")
        new_base = self.commit("original project adopted result")
        (self.repo / "value").write_text("uncommitted user changes")
        next_trial = observe_revision(self.engine)
        self.assertIsNotNone(next_trial)
        child = next_trial.load()
        self.assertEqual(
            (child["base"], child["predecessor"], child["rounds"]),
            (new_base, str(self.engine.directory), []),
        )
        self.assertEqual(child["inherited_guards"], ["value"])
        proof = next_trial.status()["check_evidence"]["value"]
        self.assertEqual(
            (proof["outcome"], proof["event"]), ("passed", "_revision-" + child["base"])
        )
        self.assertIn("fixed", proof["first"])
        self.assertEqual(next_trial.guards(child), {"value"})
        self.assertEqual(child["feedback"], ["Keep the original output format."])
        self.assertEqual(child["controller_installation"], original["controller_installation"])
        self.assertEqual(child["calls_today"], 5)
        self.assertEqual(child["failures"], {"historical-failure": 2})
        self.assertEqual((next_trial.worktree / "value").read_text(), "fixed")
        self.assertEqual((self.repo / "value").read_text(), "uncommitted user changes")
        self.assertEqual(git(self.engine.worktree, "rev-parse", "HEAD").strip(), self.base)
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")
        self.assertTrue((next_trial.inbox / "entered.json").is_file())
        self.assertTrue(self.engine.signal("late", "example", "Arrived during handoff"))
        self.assertTrue((next_trial.inbox / "late.json").is_file())
        self.assertFalse(self.engine.signal("late", "feedback", "Replay"))

        self.assertEqual(observe_revision(self.engine).directory, next_trial.directory)
        self.assertIsNone(observe_revision(next_trial))
        self.assertEqual(self.probes, ["fixed"])
        self.assertFalse(self.engine.step(lambda *_: self.fail("retired trial spent tokens")))
        while next_trial.step(lambda *_: self.fail("daily call budget was reset")):
            pass
        self.assertEqual(self.probes, ["fixed", "fixed", "fixed"])
        self.assertEqual(
            set(next_trial.load()["processed"]),
            {"startup", "entered", "late", f"_revision-{new_base}"},
        )
        self.assertEqual(next_trial.status()["agent_calls_today"], 5)

    def project_command(self, *args):
        with (
            contextlib.chdir(self.repo),
            patch("self_improve.cli.default_state", return_value=self.engine.directory),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(main(list(args)), 0)
        return output.getvalue().strip()

    def test_run_follows_committed_source_once_and_rechecks_the_previous_result(self):
        self.previous_round()
        self.engine.signal("queued", "example", "Keep the previous result")
        (self.repo / "value").write_text("fixed")
        new_base = self.commit("adopt the earlier fix")
        with patch("self_improve.cli.host_proposer", return_value=lambda *_: self.fail("unneeded proposal")):
            self.project_command("run")
            first = json.loads(self.project_command("status"))
            self.assertEqual(first["base"], new_base)
            self.assertEqual(first["check_evidence"]["value"]["outcome"], "passed")
            self.assertEqual(first["pending_signals"], 0)
            observed = list(self.probes)
            self.project_command("run")
        self.assertEqual(self.probes, observed)
        self.assertEqual(json.loads(self.project_command("status"))["worktree"], first["worktree"])
        self.assertEqual(self.engine.load()["base"], self.base)

    def test_signal_identity_survives_handoff_from_older_trial_state(self):
        def unexpected(*_):
            self.fail("these feedback signals do not request a proposal")

        self.assertTrue(self.engine.signal("delivered", "feedback", "Keep first delivery"))
        while self.engine.step(unexpected):
            pass
        self.assertTrue(self.engine.signal("still-queued", "feedback", "Keep the pending delivery"))
        (self.repo / "value").write_text("second")
        self.commit("second revision")
        child = observe_revision(self.engine)
        self.assertFalse(child.signal("delivered", "feedback", "Duplicate sent to current state"))
        self.assertFalse(self.engine.signal("delivered", "feedback", "Duplicate sent to the old state"))
        self.assertTrue((child.inbox / "startup.json").is_file())
        self.assertIn("still-queued", [event["id"] for event in child.events(child.load())])
        self.assertFalse(child.signal("still-queued", "feedback", "Duplicate still pending"))
        while child.step(unexpected):
            pass

        legacy = child.load()
        legacy.pop("inherited_signal_ids", None)
        child.save(legacy)
        self.assertFalse(child.signal("delivered", "feedback", "Duplicate after upgrading an old trial"))
        (self.repo / "value").write_text("third")
        self.commit("third revision")
        active = observe_revision(child)
        self.assertFalse(active.signal("delivered", "feedback", "Duplicate two commits later"))
        self.assertFalse(active.signal("still-queued", "feedback", "Previously queued, now complete"))
        self.assertTrue(active.signal("new-delivery", "feedback", "A new signal"))
        ids = {event["id"] for event in active.events(active.load())}
        self.assertTrue({"startup", "new-delivery"}.issubset(ids))
        self.assertTrue({"delivered", "still-queued"}.isdisjoint(ids))

    def test_handoff_signal_history_keeps_input_validation(self):
        self.engine.signal("delivered", "feedback", "Original feedback")
        while self.engine.step(lambda *_: self.fail("unexpected proposal")):
            pass
        (self.repo / "value").write_text("second")
        self.commit("second revision")
        child = observe_revision(self.engine)
        with self.assertRaisesRegex(LoopError, "Invalid identifier"):
            child.signal("delivered", "bad kind", "Malformed feedback")

    def test_handoff_keeps_internal_checks_distinct_from_feedback(self):
        (self.repo / "value").write_text("second")
        self.commit("second revision")
        second = git(self.repo, "rev-parse", "HEAD").strip()
        old_check_id = f"revision-{second}"
        child = observe_revision(self.engine)
        while child.step(lambda *_: self.fail("unexpected proposal")):
            pass

        (self.repo / "value").write_text("third")
        self.commit("third revision")
        third = git(self.repo, "rev-parse", "HEAD").strip()
        next_check_id = f"revision-{third}"
        self.assertTrue(child.signal(next_check_id, "revision", "Keep this feedback"))
        active = observe_revision(child)
        state = active.load()
        events = {event["id"]: event for event in active.events(state)}
        self.assertTrue(active.signal(old_check_id, "feedback", "First feedback using this ID"))
        explicit = events[next_check_id]
        automatic = events["_" + next_check_id]
        self.assertEqual(explicit["message"], "Keep this feedback")
        self.assertEqual(automatic["kind"], "revision")
        self.assertFalse(active.signal(next_check_id, "revision", "Replay"))

        check = state["settings"]["checks"][0]
        state["observations"] = {
            check["id"]: {
                "event": next_check_id, "source": "baseline", "outcome": "passed", "after_rounds": [],
            }
        }
        self.assertTrue(covered_handoff_check(state, automatic, check))
        self.assertFalse(covered_handoff_check(state, explicit, check))

    def test_manual_signals_with_automatic_style_are_deduplicated(self):
        manual_id = "scheduled-2027-01-01"
        manual_message = "Check a business case first observed on this date."
        legacy_id = "scheduled-business-case"
        legacy_message = "Recheck the project's daily offline checks."
        self.assertTrue(self.engine.signal(manual_id, "scheduled", manual_message))
        self.assertTrue(self.engine.signal(legacy_id, "scheduled", legacy_message))
        legacy_path = self.engine.inbox / (legacy_id + ".json")
        legacy = json.loads(legacy_path.read_text())
        legacy.pop("automatic")
        legacy_path.write_text(json.dumps(legacy))

        while self.engine.step(lambda *_: self.fail("unexpected proposal")):
            pass
        (self.repo / "value").write_text("next")
        self.commit("New baseline")
        child = observe_revision(self.engine)
        self.assertFalse(child.signal(manual_id, "scheduled", manual_message))
        self.assertFalse(child.signal(legacy_id, "scheduled", legacy_message))

    def test_handoff_reuses_only_completed_checks_for_the_same_baseline(self):
        settings = self.engine.load()["settings"]
        template = {**settings["checks"][0], "stdout": "expected", "inconclusive_exit": 77}
        settings["checks"] = [
            {**template, "id": name, "on": kinds}
            for name, kinds in {
                "both": ["*"], "startup-only": ["startup"], "revision-only": ["revision"],
                "recovers": ["*"], "unavailable": ["*"],
            }.items()
        ]
        config = self.root / "handoff-config.json"
        config.write_text(json.dumps(settings))
        engine = Engine(self.root / "handoff")
        engine.initialize(self.repo, config, "HEAD")
        calls: Counter[str] = Counter()

        def verify(snapshot, check, _settings):
            name = check["id"]
            calls[name] += 1
            setup_unavailable = name == "unavailable" or (name == "recovers" and calls[name] == 1)
            if setup_unavailable and (snapshot / "value").read_text() == "next":
                return ProbeResult(77, "setup unavailable", "")
            return ProbeResult(0, "expected", "")

        def unexpected(*_):
            self.fail("a healthy or unavailable check requested a proposal")

        with patch.object(Engine, "check", side_effect=verify):
            while engine.step(unexpected):
                pass
            self.assertNotIn("revision-only", calls)
            calls.clear()
            (self.repo / "value").write_text("next")
            sha = self.commit("New business source snapshot")
            child = observe_revision(engine)
            while child.step(unexpected):
                pass
            self.assertEqual(calls, {
                "both": 1, "startup-only": 1, "revision-only": 1, "recovers": 2, "unavailable": 4,
            })
            proof = child.status()["check_evidence"]
            self.assertEqual(proof["both"]["event"], f"_revision-{sha}")
            self.assertEqual(proof["recovers"]["event"], f"_recheck-{sha}")
            self.assertEqual(proof["revision-only"]["outcome"], "passed")
            self.assertEqual(proof["unavailable"]["outcome"], "inconclusive")
            self.assertTrue(child.signal("confirmed-new-feedback", "feedback", "Run a new check."))
            while child.step(unexpected):
                pass
            self.assertEqual(calls["both"], 2)
            self.assertEqual(child.status()["check_evidence"]["both"]["event"], "confirmed-new-feedback")

    def test_run_keeps_an_explicitly_pinned_baseline(self):
        pinned = Engine(self.root / "pinned")
        pinned.initialize(self.repo, self.root / "config.json", self.base)
        (self.repo / "value").write_text("fixed")
        self.commit("new source commit")
        self.project_command("--state", str(pinned.directory), "run")
        self.assertEqual(pinned.load()["base"], self.base)
        self.assertNotIn("successor", pinned.load())
        self.assertEqual(pinned.load()["processed"], ["startup"])

    def test_run_preserves_unreviewed_work_before_following_a_new_commit(self):
        self.previous_round("pending")
        (self.repo / "value").write_text("fixed")
        new_base = self.commit("source independently adopts the round")
        self.project_command("run")
        self.assertNotIn("successor", self.engine.load())
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "pending")
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")
        self.assertIn("Review or reject", self.engine.load()["revision_notice"]["reason"])
        summary = self.project_command("status", "--summary")
        self.assertIn(f"Source revision {new_base[:12]} is waiting.", summary)
        self.assertIn("Review or reject the pending rounds", summary)
        self.project_command("accept", "1")
        self.project_command("run")
        self.assertEqual(json.loads(self.project_command("status"))["base"], new_base)

    def next_revision_with_pending_round(self):
        self.previous_round()
        parent = self.engine.load()
        parent["rounds"][0]["preview_html"] = "old preview"
        self.engine.save(parent)
        (self.repo / "value").write_text("new base")
        self.commit("next revision")
        child = observe_revision(self.engine)
        state = child.load()
        row = dict(parent["rounds"][0])
        row.update(
            summary="Fix the current revision",
            status="pending",
            preview_html="new preview",
            changes=[{"path": "value", "before": "new base", "after": "fixed"}],
        )
        state["rounds"] = [row]
        (child.worktree / "value").write_text("fixed")
        child.save(state)
        return child

    def test_project_reviews_and_exports_the_current_round_but_can_inspect_archived_rounds(self):
        child = self.next_revision_with_pending_round()
        self.assertEqual(
            json.loads(self.project_command("status"))["worktree"], str(child.worktree)
        )
        initial = ("--state", str(self.engine.directory))
        active = json.loads(self.project_command(*initial, "status"))
        self.assertEqual(active["state_directory"], str(child.directory))
        self.assertIn(
            f"Trial state: {child.directory}",
            self.project_command(*initial, "status", "--summary"),
        )
        self.assertIn("1. Fix the current revision", self.project_command("status", "--summary"))
        self.assertEqual(Path(self.project_command("preview", "1")).read_text(), "new preview")
        self.assertEqual(
            Path(
                self.project_command("--state", str(self.engine.directory), "preview", "1")
            ).read_text(),
            "old preview",
        )
        self.project_command("accept", "1")
        self.assertEqual(child.load()["rounds"][0]["status"], "reviewed")
        destination = self.root / "result"
        self.project_command("--state", active["state_directory"], "export", str(destination))
        self.assertEqual(git(destination, "rev-parse", "HEAD^").strip(), child.load()["base"])
        historical = self.root / "historical"
        self.project_command(*initial, "export", str(historical))
        self.assertEqual(git(historical, "rev-parse", "HEAD^").strip(), self.base)

    def test_archived_worktree_defaults_follow_the_active_trial_and_keep_explicit_reviews(self):
        child = self.next_revision_with_pending_round()
        original = self.engine.directory
        with patch("self_improve.cli.Path.cwd", return_value=self.engine.worktree):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["status"]), 0)
            self.assertEqual(json.loads(output.getvalue())["state_directory"], str(child.directory))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["preview", "1"]), 0)
            self.assertEqual(Path(output.getvalue().strip()).read_text(), "new preview")
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["--state", str(original), "preview", "1"]), 0)
            self.assertEqual(Path(output.getvalue().strip()).read_text(), "old preview")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["signal", "from-archive", "feedback", "Continue current trial"]), 0)
        self.assertTrue((child.inbox / "from-archive.json").is_file())
        self.assertFalse((self.engine.inbox / "from-archive.json").exists())

    def legacy_named_worktree_chain(self):
        initial = Engine(self.root / "selected-trial")
        initial.initialize(self.repo / "value", self.root / "config.json", "HEAD")
        chain = [initial]
        for value in ("middle base", "latest base"):
            (self.repo / "value").write_text(value)
            self.commit(value)
            successor = observe_revision(chain[-1])
            self.assertIsNotNone(successor)
            chain.append(successor)
        return chain

    def test_resource_abort_during_automatic_checkout_waits_for_resume(self):
        (self.repo / "value").write_text("new revision")
        self.commit("new revision")
        before = set(self.root.iterdir())
        stop = self.engine.directory / "stop.requested"
        pauses = 0

        def stop_after_another_poll(_delay):
            nonlocal pauses
            pauses += 1
            if pauses == 2:
                stop.touch()

        with (
            patch.object(Engine, "_checkout_trial", side_effect=LocalBudgetError("disk limit")) as checkout,
            patch("self_improve.cli.time.monotonic", side_effect=range(100, 400, 20)),
            patch("self_improve.cli.time.sleep", side_effect=stop_after_another_poll),
        ):
            watch(self.engine, stop)
        checkout.assert_called_once()
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertIn("disk limit", self.engine.load()["pause_reason"])
        self.assertIsNone(observe_revision(self.engine))
        self.engine.resume()
        self.assertIsNotNone(observe_revision(self.engine))

    def test_busy_handoff_does_not_leave_an_unregistered_checkout(self):
        (self.repo / "value").write_text("new revision")
        self.commit("new revision")
        before = set(self.root.iterdir())
        with (
            patch("self_improve.updates._inherit", side_effect=LocalAdmissionError("occupied")),
            self.assertRaisesRegex(LocalAdmissionError, "occupied"),
        ):
            observe_revision(self.engine)
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertNotIn("successor", self.engine.load())
        self.assertIsNotNone(observe_revision(self.engine))

    def test_a_fourth_checkout_waits_until_an_old_checkout_is_archived(self):
        initial, _, active = self.legacy_named_worktree_chain()
        (self.repo / "value").write_text("next base")
        self.commit("next base")
        self.assertIsNone(observe_revision(active))
        self.assertIn("Three trial checkouts", active.load()["revision_notice"]["reason"])
        initial.worktree.rename(initial.directory / "archived-checkout")
        advanced = observe_revision(active)
        self.assertIsNotNone(advanced)
        self.assertTrue(initial.state_path.exists())

    def test_explicit_start_registers_every_legacy_worktree_in_the_verified_chain(self):
        initial, middle, active = self.legacy_named_worktree_chain()
        worktrees = (initial.worktree, middle.worktree, active.worktree)
        markers = [
            Path(git(tree, "rev-parse", "--absolute-git-dir").strip()) / "beaverloop-state.json"
            for tree in worktrees
        ]
        before = git(self.repo, "worktree", "list", "--porcelain")
        explicit = ["--state", str(initial.directory), "start"]
        targets = [[], *[[str(path)] for tree in worktrees for path in (tree, tree / "value")]]
        for target in targets:
            with self.subTest(target=target):
                for marker in markers:
                    marker.unlink(missing_ok=True)
                with (
                    patch("self_improve.cli.Path.cwd", return_value=middle.worktree),
                    patch("self_improve.cli.start") as start,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(main([*explicit, *target]), 0)
                    self.assertEqual(main(["start"]), 0)
                self.assertEqual([call.args[0].directory for call in start.call_args_list], [active.directory] * 2)
                for tree in worktrees:
                    with (
                        patch("self_improve.cli.Path.cwd", return_value=tree),
                        contextlib.redirect_stdout(io.StringIO()) as output,
                    ):
                        self.assertEqual(main(["status"]), 0)
                    self.assertEqual(json.loads(output.getvalue())["state_directory"], str(active.directory))
                self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_legacy_worktrees_keep_their_selected_file_and_checkout_scope(self):
        with patch("self_improve.engine.register_trial_worktree"):
            initial, middle, active = self.legacy_named_worktree_chain()
        unrelated = self.root / "unrelated"
        git(self.repo, "worktree", "add", "--detach", str(unrelated))
        before = git(self.repo, "worktree", "list", "--porcelain")
        explicit = ["--state", str(initial.directory), "start"]
        with patch("self_improve.cli.start") as start:
            with contextlib.redirect_stderr(io.StringIO()) as error:
                self.assertEqual(main([*explicit, str(unrelated)]), 1)
            self.assertIn("This trial belongs to a different checkout", error.getvalue())
            for trial in (initial, middle, active):
                with contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(main([*explicit, str(trial.worktree / "guard.py")]), 1)
                self.assertIn("This trial uses a different entry", error.getvalue())
        start.assert_not_called()
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_project_rejection_only_updates_the_current_round_and_worktree(self):
        child = self.next_revision_with_pending_round()
        self.project_command("reject", "1", "--reason", "Keep new base")
        self.assertEqual(child.load()["rounds"][0]["status"], "rejected")
        self.assertEqual((child.worktree / "value").read_text(), "new base")
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "reviewed")
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")

    def test_identical_source_handoff_rechecks_the_reviewed_round_without_model(self):
        self.previous_round()
        original = self.engine.load()["rounds"]
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Record iteration without changing project files")
        next_commit = git(self.repo, "rev-parse", "HEAD").strip()
        child = observe_revision(self.engine)
        state = child.load()
        self.assertEqual(state["base"], next_commit)
        self.assertEqual([row["status"] for row in state["rounds"]], ["reviewed"])
        self.assertEqual((child.worktree / "value").read_text(), "fixed")
        self.assertEqual((self.repo / "value").read_text(), "base")
        self.assertEqual(self.engine.load()["rounds"], original)
        self.assertEqual(state["pending_write"], [])
        self.assertEqual(child.status()["revision_notice"]["replayed_reviewed_rounds"], "1")
        self.assertEqual(child.status()["check_evidence"]["value"]["outcome"], "passed")
        self.assertTrue(child.status()["check_evidence"]["value"]["current_code"])
        self.assertTrue(all(event["kind"] != "regression" for event in child.events(state)))
        while child.step(lambda *_: self.fail("reused repair requested a model")):
            pass
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_identical_source_handoff_keeps_review_historical_if_recheck_fails(self):
        self.previous_round()
        original = self.engine.load()["rounds"]
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Record another iteration")
        def fail_after_edit(snapshot, check, settings):
            result = (snapshot / "value").read_text()
            return ProbeResult(0, "base" if result == "base" else "cannot reproduce pass", "")

        with patch.object(Engine, "check", side_effect=fail_after_edit):
            child = observe_revision(self.engine)
        self.assertEqual(child.load()["rounds"], [])
        self.assertEqual((child.worktree / "value").read_text(), "base")
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")
        self.assertEqual(self.engine.load()["rounds"], original)
        self.assertIn("value", child.status()["revision_notice"]["reviewed_replay_failure"])
        self.assertEqual(child.status()["check_evidence"]["value"]["outcome"], "failed_once")

    def test_identical_source_handoff_does_not_replay_an_unstable_failure(self):
        self.previous_round()
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Record unstable experiment")
        probes = [ProbeResult(1, "first failure", ""), ProbeResult(0, "fixed", ""),
                  ProbeResult(1, "first failure", "")]
        with patch.object(Engine, "check", side_effect=probes):
            child = observe_revision(self.engine)
        self.assertEqual(child.load()["rounds"], [])
        self.assertEqual((child.worktree / "value").read_text(), "base")
        self.assertIn("not reproduced twice", child.status()["revision_notice"]["reviewed_replay_failure"])

    def test_legacy_display_or_capture_limit_is_insufficient_to_match_a_reviewed_failure(self):
        full = ProbeResult(1, "q" * 3501, "")
        clipped = ProbeResult(1, full.stdout[:3500], "")
        rendered = ProbeResult(1, excerpt(full.stdout), "")
        capped_report = probe_text(clipped, limit=3500)
        current_display = probe_text(full)
        for report, result in ((capped_report, clipped), (current_display, rendered), (current_display, full)):
            self.assertFalse(_matches_reviewed_failure(result, {"before": report}))
        row = {"before": current_display, "before_fingerprint": probe_fingerprint(full)}
        self.assertFalse(_matches_reviewed_failure(clipped, row))
        self.assertFalse(_matches_reviewed_failure(rendered, row))
        self.assertTrue(_matches_reviewed_failure(full, row))

    def test_identical_source_handoff_matches_the_full_failure_report_from_an_older_install(self):
        self.previous_round()
        state = self.engine.load()
        before = ProbeResult(1, "Detailed baseline failure\n" * 73, "")
        state["rounds"][0]["before"] = probe_text(before, limit=len(before.stdout))
        self.engine.save(state)
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Same sources and long failure output")

        def verify(snapshot, check, settings):
            return before if (snapshot / "value").read_text() == "base" else ProbeResult(0, "fixed", "")

        with patch.object(Engine, "check", side_effect=verify):
            child = observe_revision(self.engine)
        row, = child.load()["rounds"]
        self.assertEqual(row["before"], state["rounds"][0]["before"])
        self.assertEqual(row["status"], "reviewed")
        self.assertEqual((child.worktree / "value").read_text(), "fixed")

    def test_identical_source_handoff_cannot_reuse_review_for_a_different_stable_failure(self):
        self.previous_round()
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "commit", "--allow-empty", "-qm", "Same sources, different failure")
        with patch.object(Engine, "check", return_value=ProbeResult(1, "unrelated failure", "")):
            child = observe_revision(self.engine)
        self.assertEqual(child.load()["rounds"], [])
        self.assertEqual((child.worktree / "value").read_text(), "base")
        self.assertIn("differs from the reviewed failure", child.status()["revision_notice"]["reviewed_replay_failure"])

    def test_export_retains_evidence_from_an_automatic_revision_round(self):
        settings = self.engine.load()["settings"]
        settings["checks"][0]["on"] = ["revision"]
        config = self.root / "revision-check.json"
        config.write_text(json.dumps(settings))
        starting = Engine(self.root / "revision-start")
        starting.initialize(self.repo, config, "HEAD")
        (self.repo / "value").write_text("missing fix")
        revision = self.commit("A new revision needs a fix")
        child = observe_revision(starting)
        self.assertIsNotNone(child)

        while child.step(lambda *_: {"summary": "Fix the value", "files": {"value": "fixed"}}):
            pass
        self.assertEqual(child.load()["rounds"][0]["event"], f"_revision-{revision}")
        destination = self.root / "replayed-fix"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(main(["--state", str(child.directory), "accept", "1"]), 0, error.getvalue())
            self.assertEqual(main(["--state", str(child.directory), "export", str(destination)]),
                             0, error.getvalue())
        self.assertEqual((destination / "value").read_text(), "fixed")

    def test_verified_old_fix_missing_from_new_baseline_is_reproduced_in_new_trial(self):
        self.previous_round()
        (self.repo / "value").write_text("another implementation")
        self.commit("different implementation")
        child = refresh_trial(self.engine, self.root / "new")
        state = child.load()
        self.assertEqual(state["rounds"], [])
        self.assertEqual(state["inherited_guards"], [])
        proof = child.status()["check_evidence"]["value"]
        self.assertEqual(proof["outcome"], "failed_once")
        self.assertIn("another implementation", proof["first"])
        revisit = [event for event in child.events(state) if event["kind"] == "regression"]
        self.assertEqual(revisit[0]["checks"], ["value"])
        self.assertEqual(self.probes, ["another implementation"])
        self.assertEqual(refresh_trial(self.engine, self.root / "new").directory, child.directory)
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")

    def test_changed_verifier_cannot_be_credited_as_the_same_pass(self):
        self.previous_round()
        (self.repo / "guard.py").write_text("# looser verifier")
        (self.repo / "value").write_text("fixed")
        self.commit("changed acceptance contract")
        result = observe_revision(self.engine)
        child = result.load()
        self.assertEqual(result.status()["check_evidence"]["value"], {"outcome": "unrecorded"})
        self.assertEqual(child["inherited_guards"], [])
        self.assertIn("value", child["revision_notice"]["changed_or_unconfirmed_checks"])
        self.assertIn(
            "Recheck prior evidence for value on this revision.",
            self.project_command("status", "--summary"),
        )
        self.assertEqual(result.status()["revision_notice"]["changed_verifiers"], "value")
        while result.step(lambda *_: self.fail("the revised check passed")):
            pass
        after = result.status()
        self.assertEqual(after["check_evidence"]["value"]["outcome"], "passed")
        self.assertNotIn("changed_or_unconfirmed_checks", after["revision_notice"])
        self.assertEqual(after["revision_notice"]["changed_verifiers"], "value")
        self.assertIn("Verification changed on this revision: value.", self.project_command("status", "--summary"))

        original_branch = git(self.repo, "symbolic-ref", "--short", "HEAD").strip()
        (self.repo / "extra").write_text("later change")
        next_sha = self.commit("Start another handoff")
        (result.worktree / "value").write_text("manual edit to preserve")
        self.assertIsNone(observe_revision(result))
        waiting = result.status()["revision_notice"]
        self.assertEqual(waiting["sha"], next_sha)
        self.assertEqual(waiting["changed_verifiers"], "value")

        git(self.repo, "switch", "--detach", child["base"])
        self.assertIsNone(observe_revision(result))
        restored = result.status()["revision_notice"]
        self.assertEqual(restored["sha"], child["base"])
        self.assertEqual(restored["changed_verifiers"], "value")

        git(self.repo, "switch", original_branch)
        (result.worktree / "value").write_text("fixed")
        self.assertIsNotNone(observe_revision(result))
        retired = result.status()["revision_notice"]
        self.assertEqual(retired["sha"], next_sha)
        self.assertEqual(retired["changed_verifiers"], "value")

    def test_resolved_handoff_failure_is_retained_as_history_only(self):
        self.previous_round()
        state = self.engine.load()
        state["calls_today"] = 0
        self.engine.save(state)
        (self.repo / "value").write_text("committed regression")
        self.commit("Expose a failure in a previously verified behavior")
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        notice = child.status()["revision_notice"]
        self.assertEqual(notice["checks_to_reproduce"], "value")
        self.assertEqual(notice["initially_failed_checks"], "value")

        def propose(_context, _timeout):
            noticed = child.status()["revision_notice"]
            self.assertNotIn("checks_to_reproduce", noticed)
            self.assertEqual(noticed["initially_failed_checks"], "value")
            return {"summary": "Restore the verified behavior", "files": {"value": "fixed"}}

        while child.step(propose):
            pass
        after = child.status()
        self.assertEqual(after["check_evidence"]["value"]["outcome"], "passed")
        self.assertNotIn("checks_to_reproduce", after["revision_notice"])
        self.assertEqual(after["revision_notice"]["initially_failed_checks"], "value")

    def test_revision_recheck_protects_current_passes_without_reusing_old_evidence(self):
        (self.repo / "secondary").write_text("retained")
        self.commit("Add another verified output")
        settings = self.engine.load()["settings"]
        settings["allow"].append("secondary")
        settings["checks"].append(
            {**settings["checks"][0], "id": "secondary", "stdout": "retained"}
        )
        config = self.root / "two-checks.json"
        config.write_text(json.dumps(settings))
        self.engine = Engine(self.root / "two-checks")
        self.engine.initialize(self.repo, config, "HEAD")
        self.previous_round()
        state = self.engine.load()
        state["rounds"][0]["verified_checks"].append("secondary")
        state["calls_today"] = 1
        self.engine.save(state)

        (self.repo / "guard.py").write_text("# verifier changed in the new commit")
        self.commit("Change the acceptance contract")
        child = observe_revision(self.engine)
        self.assertEqual(child.load()["inherited_guards"], [])
        self.assertEqual(Engine.revision_notice(child.load())["changed_or_unconfirmed_checks"],
                         "secondary, value")

        def propose(context, _):
            self.assertEqual(context["prior_checks_needing_fresh_evidence"], "value")
            self.assertEqual(context["changed_verifiers"], "secondary, value")
            self.assertEqual(context["protected_checks"], ["secondary"])
            return {
                "summary": "Fix one output but break the other",
                "files": {"value": "fixed", "secondary": "broken"},
            }

        def verify(snapshot, check, _settings):
            return ProbeResult(0, (snapshot / check["id"]).read_text(), "")

        with patch.object(Engine, "check", side_effect=verify):
            self.assertTrue(child.step(propose))
        self.assertEqual(child.load()["rounds"], [])
        self.assertIn("Independent check failed: secondary", child.status()["latest_attempts"][0])
        self.assertEqual((child.worktree / "secondary").read_text(), "retained")

    def test_passed_revision_recheck_protects_the_next_unrelated_change(self):
        (self.repo / "secondary").write_text("base")
        self.commit("Add a separate output")
        settings = self.engine.load()["settings"]
        settings["allow"].append("secondary")
        settings["checks"].append({
            **settings["checks"][0], "id": "secondary", "on": ["separate"],
        })
        config = self.root / "separate-checks.json"
        config.write_text(json.dumps(settings))
        self.engine = Engine(self.root / "separate-checks")
        self.engine.initialize(self.repo, config, "HEAD")
        self.previous_round()
        state = self.engine.load()
        state["calls_today"] = 0
        self.engine.save(state)

        (self.repo / "guard.py").write_text("# New committed evidence input")
        (self.repo / "value").write_text("fixed")
        self.commit("Update the source and the evidence input")
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        self.assertIn(
            "Recheck prior evidence for value on this revision.",
            self.project_command("status", "--summary"),
        )

        def verified(snapshot, check, _settings):
            return ProbeResult(0, (snapshot / check["id"]).read_text(), "")

        with patch.object(Engine, "check", side_effect=verified):
            while child.step(lambda *_: self.fail("A passing recheck does not need a proposal")):
                pass
            self.assertEqual(child.load()["calls_today"], 0)
            self.assertEqual(Engine.guards(child.load()), {"value"})
            self.assertNotIn(
                "changed_or_unconfirmed_checks", child.status()["revision_notice"]
            )
            self.assertNotIn("Recheck prior evidence", self.project_command("status", "--summary"))
            child.signal("separate-failure", "separate", "The separate output is wrong.")

            def regress(context, _timeout):
                self.assertEqual(context["protected_checks"], ["value"])
                self.assertIsNone(context["prior_checks_needing_fresh_evidence"])
                return {
                    "summary": "Fix the separate output but break the previous one",
                    "files": {"secondary": "fixed", "value": "broken"},
                }

            self.assertTrue(child.step(regress))
        self.assertIn("Independent check failed: value", child.status()["latest_attempts"][0])
        self.assertEqual((child.worktree / "value").read_text(), "fixed")
        self.assertEqual((child.worktree / "secondary").read_text(), "base")

    def test_legacy_daily_marker_needs_a_ready_ancestor_when_crossing_read_only(self):
        day = "2026-04-02"
        event_id = f"scheduled-{day}"
        bridge = Engine(self.root / "legacy-read-only")
        bridge.directory.mkdir()
        prior = self.engine.load()
        (self.repo / "note").write_text("A successor revision")
        revision = self.commit("Create the legacy successor")
        bridge_state = {
            **prior, "base": revision, "predecessor": str(self.engine.directory),
            "inspection_only": "No runnable checks", "processed": [event_id],
        }
        prior.update(
            successor=str(bridge.directory), revision_notice={"sha": revision},
            processed=[event_id], inspection_only="No runnable checks",
        )
        write_json(self.engine.inbox / f"{event_id}.json", {
            "id": event_id, "kind": "scheduled",
            "message": "Recheck the project's daily offline checks.",
            "created": f"{day}T12:00:00+00:00",
        })
        bridge.save(bridge_state)
        self.engine.save(prior)
        self.assertFalse(daily_check_recorded(bridge, bridge.load(), day))
        prior.pop("inspection_only")
        self.engine.save(prior)
        self.assertTrue(daily_check_recorded(bridge, bridge.load(), day))
        ready = bridge.load()
        ready.pop("inspection_only")
        bridge.save(ready)
        bridge.inbox.mkdir()
        startup = {
            "id": "startup", "kind": "startup", "message": "Check the initial version.",
            "created": f"{day}T12:30:00+00:00",
        }
        write_json(bridge.inbox / "startup.json", startup)
        legacy_feedback = {
            "id": event_id, "kind": "feedback", "message": "A new observation",
            "created": f"{day}T13:00:00+00:00",
        }
        write_json(bridge.inbox / f"{event_id}.json", legacy_feedback)
        self.assertTrue(daily_check_recorded(bridge, ready, day))
        self.assertIn({**legacy_feedback, "automatic": False}, bridge.events(ready))
        self.assertIn(event_id, bridge.load()["processed"])
        archived = {**ready, "successor": str(self.root / "other-trial")}
        self.assertNotIn(event_id, {item["id"] for item in bridge.events(archived)})

        successor = Engine(self.root / "recovered-feedback")
        successor.inbox.mkdir(parents=True)
        _inherit_signals(bridge, ready, successor, {**ready, "processed": []})
        recovered = json.loads((successor.inbox / f"{event_id}.json").read_text())
        self.assertEqual(recovered, {**legacy_feedback, "automatic": False})

        write_json(bridge.inbox / "startup.json", {**startup, "created": "2026-04-03T12:30:00+00:00"})
        later_handoff = Engine(self.root / "later-handoff")
        later_handoff.inbox.mkdir(parents=True)
        _inherit_signals(bridge, ready, later_handoff, {**ready, "processed": []})
        self.assertEqual(
            json.loads((later_handoff.inbox / f"{event_id}.json").read_text()), recovered
        )

        after_processing = Engine(self.root / "after-feedback")
        after_processing.inbox.mkdir(parents=True)
        observed = {**ready, "observations": {"value": {"event": event_id, "outcome": "passed"}}}
        _inherit_signals(bridge, observed, after_processing, {**ready, "processed": []})
        self.assertFalse((after_processing.inbox / f"{event_id}.json").is_file())
        _inherit_signals(bridge, {**ready, "processed": ["startup", event_id]},
                         after_processing, {**ready, "processed": []})
        self.assertFalse((after_processing.inbox / f"{event_id}.json").is_file())

        write_json(bridge.inbox / f"{event_id}.json", recovered)
        _inherit_signals(bridge, ready, after_processing, {**ready, "processed": []})
        self.assertFalse((after_processing.inbox / f"{event_id}.json").is_file())

        prior["inspection_only"] = "The legacy daily check was skipped."
        self.engine.save(prior)
        write_json(bridge.inbox / f"{event_id}.json", legacy_feedback)
        self.assertFalse(daily_check_recorded(bridge, ready, day))
        unchecked_origin = Engine(self.root / "legacy-unchecked-daily")
        unchecked_origin.inbox.mkdir(parents=True)
        _inherit_signals(bridge, ready, unchecked_origin, {**ready, "processed": []})
        self.assertEqual(
            json.loads((unchecked_origin.inbox / f"{event_id}.json").read_text()), recovered
        )
        restore_legacy_daily_feedback(bridge, bridge.load())
        state = bridge.load()
        self.assertFalse(daily_check_recorded(bridge, state, day))
        self.assertNotIn(event_id, state["processed"])
        self.assertIn(legacy_feedback, bridge.events(state))
        state["processed"].append(event_id)
        bridge.save(state)
        self.assertNotIn(event_id, {item["id"] for item in bridge.events(bridge.load())})

        prior.pop("inspection_only")
        self.engine.save(prior)
        bridge.save(ready)
        restore_legacy_daily_feedback(bridge, bridge.load())
        state = bridge.load()
        self.assertTrue(daily_check_recorded(bridge, state, day))
        self.assertIn(f"_{event_id}", state["processed"])
        self.assertNotIn(event_id, state["processed"])

    def test_daily_check_stays_due_and_is_not_repeated_after_version_changes(self):
        started, day = "2026-04-01T23:55:00+00:00", "2026-04-02T00:01:00+00:00"
        startup = self.engine.inbox / "startup.json"
        event = json.loads(startup.read_text())
        startup.write_text(json.dumps({**event, "created": started}))
        scheduled = "_scheduled-2026-04-02"
        manual = "scheduled-2026-04-02"
        (self.repo / "value").write_text("Update the source before the first poll")
        self.commit("Change source on the next date")
        with (
            patch("self_improve.engine.now", return_value=day),
            patch("self_improve.cli.now", return_value=day),
            patch("self_improve.updates.now", return_value=day),
        ):
            child = observe_revision(self.engine)
            self.assertIsNotNone(child)
            self.assertTrue(child.signal(manual, "feedback", "Real feedback on the scheduled date"))
            _queue_daily_check(child)
            _queue_daily_check(child)
            pending = [item["id"] for item in child.events(child.load())]
            self.assertEqual(pending.count(scheduled), 1)
            self.assertEqual(pending.count(manual), 1)
            while child.step(lambda *_: self.fail("No candidate needed for these events")):
                pass
            self.assertIn(scheduled, child.load()["processed"])
            (self.repo / "value").write_text("Update the source again on the same date")
            self.commit("Change source after the daily check is done")
            further = observe_revision(child)
            self.assertIsNotNone(further)
            _queue_daily_check(further)
            self.assertIn(scheduled, further.load()["processed"])
            self.assertNotIn(scheduled, [item["id"] for item in further.events(further.load())])

    def test_pending_and_manual_changes_survive_and_can_unblock(self):
        self.previous_round("pending")
        (self.repo / "value").write_text("fixed")
        self.commit("new source")
        self.assertIsNone(observe_revision(self.engine))
        self.assertIn("pending rounds", self.engine.load()["revision_notice"]["reason"])
        with self.assertRaisesRegex(LoopError, "pending rounds"):
            refresh_trial(self.engine, self.root / "later")
        self.engine.review(1, None)
        manual = self.engine.worktree / "notes"
        manual.write_text("preserve")
        self.assertIsNone(observe_revision(self.engine))
        self.assertEqual(manual.read_text(), "preserve")
        self.assertIn("manual changes", self.engine.load()["revision_notice"]["reason"])
        manual.rename(self.root / "my-notes")
        self.assertIsNotNone(observe_revision(self.engine))

    def test_rejected_preference_survives_and_different_history_needs_explicit_revision(self):
        self.previous_round("rejected")
        git(self.repo, "checkout", "--orphan", "another")
        (self.repo / "value").write_text("another")
        self.commit("unrelated history")
        self.assertIsNone(observe_revision(self.engine))
        self.assertIn("different history", self.engine.load()["revision_notice"]["reason"])
        child = refresh_trial(self.engine, self.root / "chosen")
        self.assertEqual(child.load()["rejected_checks"], ["value"])

    def test_kill_between_retiring_parent_and_publishing_child_state_recovers_one_budget(self):
        self.previous_round()
        (self.repo / "value").write_text("fixed")
        self.commit("next")
        normal_replace = os.replace

        def interrupted(source, target):
            if Path(source).name == "handoff-state.json":
                raise KeyboardInterrupt()
            normal_replace(source, target)

        with (
            patch("self_improve.updates.os.replace", side_effect=interrupted),
            self.assertRaises(KeyboardInterrupt),
        ):
            observe_revision(self.engine)
        old = self.engine.load()
        self.assertTrue(old["successor"])
        target = Path(old["successor"])
        output = target / "state.json"
        staged = target / "handoff-state.json"
        pending = staged.read_text()
        self.assertFalse(output.exists())
        staged.write_text(json.dumps({**json.loads(pending), "repo": str(self.root / "different")}))
        with self.assertRaisesRegex(LoopError, "does not match this trial"):
            observe_revision(self.engine)
        self.assertFalse(output.exists())
        staged.write_text(pending)
        child = observe_revision(self.engine)
        self.assertEqual(child.directory, Path(old["successor"]))
        self.assertEqual(child.load()["calls_today"], 5)
        self.assertTrue((child.inbox / "startup.json").is_file())
