import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.engine import Engine, now
from self_improve.project import LoopError, git
from self_improve.sandbox import ProbeResult
from self_improve.updates import observe_revision, refresh_trial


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
        self.engine.signal("entered", "feedback", "Actual feedback")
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
        self.assertEqual(next_trial.guards(child), {"value"})
        self.assertEqual(child["feedback"], ["Keep the original output format."])
        self.assertEqual(child["calls_today"], 5)
        self.assertEqual(child["failures"], {"historical-failure": 2})
        self.assertEqual((next_trial.worktree / "value").read_text(), "fixed")
        self.assertEqual((self.repo / "value").read_text(), "uncommitted user changes")
        self.assertEqual(git(self.engine.worktree, "rev-parse", "HEAD").strip(), self.base)
        self.assertEqual((self.engine.worktree / "value").read_text(), "fixed")
        self.assertTrue((next_trial.inbox / "entered.json").is_file())
        self.assertTrue(self.engine.signal("late", "feedback", "Arrived during handoff"))
        self.assertTrue((next_trial.inbox / "late.json").is_file())
        self.assertFalse(self.engine.signal("late", "feedback", "Replay"))

        self.assertEqual(observe_revision(self.engine).directory, next_trial.directory)
        self.assertIsNone(observe_revision(next_trial))
        self.assertEqual(self.probes, ["fixed"])
        self.assertFalse(self.engine.step(lambda *_: self.fail("retired trial spent tokens")))
        self.assertFalse(next_trial.step(lambda *_: self.fail("daily call budget was reset")))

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
        child = observe_revision(self.engine).load()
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
