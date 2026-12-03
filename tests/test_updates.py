import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import _queue_daily_check, main
from self_improve.engine import Engine, now
from self_improve.maintenance_delivery import FILE as CLEANUP_RECEIPT
from self_improve.maintenance_feed import FILE as MAINTENANCE_RECEIPT
from self_improve.project import LoopError, git, write_json
from self_improve.sandbox import ProbeResult
from self_improve.updates import (
    _inherit_signals,
    daily_check_recorded,
    observe_revision,
    refresh_trial,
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
                "before": "base",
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
        self.project_command("export", str(destination))
        self.assertEqual(git(destination, "rev-parse", "HEAD^").strip(), child.load()["base"])

    def test_project_rejection_only_updates_the_current_round_and_worktree(self):
        child = self.next_revision_with_pending_round()
        self.project_command("reject", "1", "--reason", "Keep new base")
        self.assertEqual(child.load()["rounds"][0]["status"], "rejected")
        self.assertEqual((child.worktree / "value").read_text(), "new base")
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "reviewed")
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")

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

        def propose(context, _):
            self.assertEqual(context["prior_checks_needing_fresh_evidence"], "secondary, value")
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
        self.assertFalse((Path(old["successor"]) / "state.json").exists())
        child = observe_revision(self.engine)
        self.assertEqual(child.directory, Path(old["successor"]))
        self.assertEqual(child.load()["calls_today"], 5)
        self.assertTrue((child.inbox / "startup.json").is_file())
