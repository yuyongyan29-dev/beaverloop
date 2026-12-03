import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.cli import main
from self_improve.engine import FOCUS_EVIDENCE, Engine, now
from self_improve.project import LoopError, git
from self_improve.sandbox import ProbeResult
from self_improve.updates import observe_revision

ROOT = Path(__file__).resolve().parents[1]


class IterationContracts(unittest.TestCase):
    def test_real_self_maintenance_contracts(self):
        for name in ("probe.py", "priority.py"):
            with self.subTest(name=name):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "examples" / "self_host" / name)],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), "OK")

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repo = base / "repo"
        self.repo.mkdir()
        self.config = base / "config.json"
        self.engine = Engine(base / "state")
        git(self.repo, "init", "-q")
        (self.repo / "page.html").write_text("<details>Summary</details>")
        (self.repo / "helper.txt").write_text("no")
        (self.repo / "DESIGN.md").write_text("Keep existing toolbar spacing.")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "baseline",
        )

    def test_unsupported_repository_enters_inspection_only(self):
        self.engine.initialize(self.repo, None, "HEAD")
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected call")))
        self.assertTrue(self.engine.status()["inspection_only"])
        self.assertEqual(self.engine.status()["agent_calls_today"], 0)

    def test_limit_updates_preserve_spent_calls_and_frozen_scope(self):
        self.engine.initialize(self.repo, None, "HEAD")
        original = self.engine.load()
        self.engine.configure("Review exports", 4, 2, model="next-model")
        updated = self.engine.load()
        self.assertEqual(updated["settings"]["goal"], "Review exports")
        self.assertEqual(self.engine.status()["model"], "next-model")
        self.assertEqual(updated["settings"].get("host"), original["settings"].get("host"))
        self.assertEqual(updated["settings"]["max_calls_per_day"], 4)
        self.assertEqual(updated["settings"]["max_pending"], 2)
        self.assertEqual(updated["calls_today"], original["calls_today"])
        self.assertEqual(updated["contract_sha256"], original["contract_sha256"])

    def test_change_host_uses_the_new_default_or_an_explicit_model(self):
        self.engine.initialize(self.repo, None, "HEAD", host="codex")
        self.engine.configure(None, None, None, model="codex-model")
        original = self.engine.load()

        self.engine.configure(None, None, None, host="codex")
        self.assertEqual(self.engine.status()["model"], "codex-model")
        self.engine.configure(None, None, None, host="pi")
        self.assertEqual(
            (self.engine.status()["host"], self.engine.status()["model"]), ("pi", None)
        )
        self.engine.configure(None, None, None, host="codex", model="other-model")
        self.assertEqual(self.engine.status()["model"], "other-model")
        self.assertEqual(self.engine.load()["calls_today"], original["calls_today"])
        self.assertEqual(self.engine.load()["contract_sha256"], original["contract_sha256"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires the local trial CLI")
    def test_invalid_combined_configuration_preserves_the_trial(self):
        self.engine.initialize(self.repo, None, "HEAD", host="codex")
        original = self.engine.load()
        command = [
            "--state", str(self.engine.directory), "configure", "--focus", "frontend",
        ]
        for extra, error in (
            (["--model", " "], "nonempty model"),
            (["--goal", " ", "--daily-calls", "4"], "nonempty trial goal"),
            (["--add-check", str(self.config)], "Use --add-check separately"),
        ):
            with self.subTest(extra=extra), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(main([*command, *extra]), 1)
                self.assertIn(error, stderr.getvalue())
                self.assertEqual(self.engine.load(), original)

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_linked_frontend_reference_is_readable_and_its_target_is_protected(self):
        (self.repo / "TOOLBAR.md").symlink_to("DESIGN.md")
        git(self.repo, "add", "TOOLBAR.md")
        git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qm", "link to the existing design")
        self.config.write_text(json.dumps({
            "goal": "Preserve the existing toolbar",
            "allow": ["helper.txt", "DESIGN.md", "TOOLBAR.md"],
            "frontend_references": ["TOOLBAR.md"],
            "checks": [{"id": "page", "focus": "frontend",
                        "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                        "stdout": "yes"}],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD", focus="frontend")

        def propose(context, _timeout):
            design = context["frontend_design"]
            self.assertEqual(design["status"], "available")
            self.assertEqual(design["references"], [{"path": "TOOLBAR.md",
                "excerpt": "Keep existing toolbar spacing.", "truncated": False}])
            self.assertEqual(list(context["sources"]), ["helper.txt"])
            return {"summary": "Restore the existing behavior", "files": {"helper.txt": "yes"}}

        self.assertTrue(self.engine.step(propose))
        self.assertEqual(self.engine.load()["rounds"][0]["verified_checks"], ["page"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_named_focus_prioritizes_matching_check_without_expanding_edit_scope(self):
        choices = ("frontend", "backend", "database", "architecture")
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Keep the workflow running",
                    "allow": ["helper.txt", "DESIGN.md"],
                    "frontend_references": ["DESIGN.md", "LOCAL_ONLY.md"],
                    "checks": [
                        {
                            "id": name,
                            "focus": name,
                            "edit_paths": ["*"],
                            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                            "stdout": "yes",
                        }
                        for name in choices
                    ],
                }
            )
        )

        def replay(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], context["focus"])
            self.assertEqual(context["project_edit_limit"], ["helper.txt", "DESIGN.md"])
            self.assertTrue(context["focus_evidence"])
            self.assertEqual(list(context["sources"]), ["helper.txt"])
            if context["focus"] == "frontend":
                design = context["frontend_design"]
                self.assertEqual(design["status"], "unconfirmed")
                self.assertEqual(design["unavailable"], ["LOCAL_ONLY.md"])
                self.assertEqual(
                    design["references"],
                    [
                        {
                            "path": "DESIGN.md",
                            "excerpt": "Keep existing toolbar spacing.",
                            "truncated": False,
                        }
                    ],
                )
            else:
                self.assertNotIn("frontend_design", context)
            return {"summary": "Work through chosen priority", "files": {"helper.txt": "yes"}}

        for direction in choices:
            with self.subTest(focus=direction):
                trial = Engine(self.config.parent / direction)
                self.assertEqual(
                    main(
                        [
                            "--state",
                            str(trial.directory),
                            "init",
                            str(self.repo),
                            "--config",
                            str(self.config),
                            "--focus",
                            direction,
                        ]
                    ),
                    0,
                )
                while trial.step(replay):
                    pass
                state = trial.load()
                self.assertEqual(len(state["settings"]["checks"]), len(choices))
                self.assertEqual(state["rounds"][0]["check"], direction)
                self.assertEqual(state["calls_today"], 1)

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_fallback_proposal_uses_the_failed_checks_evidence_direction(self):
        self.config.write_text(json.dumps({
            "goal": "Keep one workflow working",
            "allow": ["helper.txt"],
            "frontend_references": ["DESIGN.md"],
            "checks": [
                {"id": "page", "focus": "frontend", "argv": ["python3", "-c", "print('OK')"],
                 "stdout": "OK\n"},
                {"id": "request", "focus": "backend",
                 "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                 "stdout": "yes"},
            ],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD", focus="frontend")

        def propose(context, _timeout):
            self.assertEqual(context["focus"], "frontend")
            self.assertEqual(context["failed_check"]["id"], "request")
            self.assertEqual(context["focus_evidence"], FOCUS_EVIDENCE["backend"])
            self.assertEqual(context["check_focus"], "backend")
            self.assertNotIn("frontend_design", context)
            return {"summary": "Repair the request", "files": {"helper.txt": "yes"}}

        self.assertTrue(self.engine.step(propose))
        self.assertEqual(self.engine.load()["rounds"][0]["verified_checks"], ["page", "request"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_switching_focus_keeps_reviewed_round_and_frozen_scope(self):
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Improve one business flow",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [
                        {
                            "id": "data",
                            "focus": "database",
                            "on": ["startup"],
                            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                            "stdout": "yes",
                        },
                        {
                            "id": "structure",
                            "focus": "architecture",
                            "on": ["feedback"],
                            "argv": [
                                "python3",
                                "-c",
                                "print('<summary>' in open('page.html').read())",
                            ],
                            "stdout": "True\n",
                        },
                    ],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD", focus="database")

        def first(context, _timeout):
            self.assertEqual(context["focus"], "database")
            return {"summary": "Preserve saved data", "files": {"helper.txt": "yes"}}

        while self.engine.step(first):
            pass
        self.engine.review(1, None)
        before = self.engine.load()
        cli = [
            "--state", str(self.engine.directory), "configure", "--focus", "architecture",
            "--goal", "Preserve the accepted data", "--host", "pi", "--model", "next-model",
            "--daily-calls", "4", "--max-pending", "2",
        ]
        self.assertEqual(main(cli), 0)
        after = self.engine.load()
        for key in ("rounds", "base", "contract_sha256", "calls_today"):
            self.assertEqual(after[key], before[key])
        for key in ("checks", "allow"):
            self.assertEqual(after["settings"][key], before["settings"][key])
        self.assertEqual(after["settings"]["goal"], "Preserve the accepted data")
        self.assertEqual(after["settings"]["host"], "pi")
        self.assertEqual(after["settings"]["model"], "next-model")
        self.assertEqual(after["settings"]["max_calls_per_day"], 4)
        self.assertEqual(after["settings"]["max_pending"], 2)
        self.engine.signal("structure-signal", "feedback", "Keep the same worktree.")

        def second(context, _timeout):
            self.assertEqual(context["focus"], "architecture")
            self.assertEqual(context["protected_checks"], ["data"])
            return {
                "summary": "Make the summary explicit",
                "files": {"page.html": "<details><summary>Summary</summary></details>"},
            }

        while self.engine.step(second):
            pass
        rounds = self.engine.load()["rounds"]
        self.assertEqual(rounds[0], before["rounds"][0])
        self.assertEqual(rounds[1]["verified_checks"], ["data", "structure"])

    def start_single_call_trial(self):
        check = {
            "id": "output",
            "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
            "stdout": "yes",
            "on": ["*"],
        }
        self.config.write_text(json.dumps({
            "goal": "Complete the output",
            "allow": ["helper.txt"],
            "max_calls_per_day": 1,
            "checks": [check],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        return self.enterContext(patch.object(
            self.engine,
            "check",
            side_effect=lambda root, *_: ProbeResult(0, (root / "helper.txt").read_text(), ""),
        ))

    def test_last_model_call_still_allows_passing_signals_to_complete(self):
        self.start_single_call_trial()
        proposal = {"summary": "Complete the output", "files": {"helper.txt": "yes"}}
        self.assertTrue(self.engine.step(lambda *_: proposal))
        self.engine.signal("retry", "retry", "Check the same output on retry.")
        while self.engine.step(lambda *_: self.fail("unexpected model call")):
            pass
        self.assertEqual(self.engine.load()["processed"], ["startup", "retry"])
        self.assertEqual(self.engine.status()["agent_calls_today"], 1)
        self.assertEqual(self.engine.status()["pending_signals"], 0)

    def test_budget_wait_leaves_failed_signals_queued_but_drains_later_passing_checks(self):
        steps = [
            {
                "id": name, "argv": ["python3", "-c", "print('yes')"],
                "stdout": expected, "on": [event],
            }
            for name, expected, event in (
                ("blocked", "no", "test.failure"),
                ("healthy", "yes", "test.passed"),
            )
        ]
        self.config.write_text(json.dumps({
            "goal": "Keep later checks independently runnable",
            "allow": ["helper.txt"],
            "max_calls_per_day": 1,
            "checks": steps,
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        state = self.engine.load()
        state["budget_day"], state["calls_today"] = now()[:10], 1
        self.engine.save(state)
        self.engine.signal("urgent-failure", "test.failure", "Check the failing output.")
        self.engine.signal("later-pass", "test.passed", "Check the other output.")
        observed = []

        def verify(_baseline, check, _settings):
            observed.append(check["id"])
            return ProbeResult(0, "yes", "")

        def unexpected(*_):
            self.fail("No model call is available.")

        with patch.object(self.engine, "check", side_effect=verify):
            while self.engine.step(unexpected):
                pass
            self.assertFalse(self.engine.step(unexpected))
            self.assertEqual(observed, ["blocked", "blocked", "healthy"])
        state = self.engine.load()
        self.assertEqual(state["processed"], ["startup", "later-pass"])
        self.assertEqual([event["id"] for event in self.engine.events(state)], ["urgent-failure"])
        self.assertEqual(state["calls_today"], 1)
        self.assertIn("Confirmed failure in blocked for signal urgent-failure.", state["activity"])
        evidence = self.engine.status()["check_evidence"]
        self.assertEqual((evidence["blocked"]["outcome"], evidence["blocked"]["event"]),
                         ("reproduced", "urgent-failure"))
        self.assertEqual((evidence["healthy"]["outcome"], evidence["healthy"]["event"]),
                         ("passed", "later-pass"))

    def test_waiting_for_model_budget_does_not_repeat_the_same_probe(self):
        probe = self.start_single_call_trial()
        state = self.engine.load()
        state["budget_day"] = now()[:10]
        state["calls_today"] = 1
        self.engine.save(state)
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected model call")))
        self.assertEqual(probe.call_count, 2)
        self.assertFalse(self.engine.step(lambda *_: self.fail("unexpected model call")))
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(self.engine.status()["pending_signals"], 1)
        self.assertIn("Confirmed failure in output for signal startup.", self.engine.status()["activity"])

        restarted = Engine(self.engine.directory)
        with patch.object(restarted, "check", side_effect=probe):
            self.assertFalse(restarted.step(lambda *_: self.fail("unexpected model call")))
            self.assertEqual(probe.call_count, 2)

        source = restarted.worktree / "helper.txt"
        source.write_text("manual edit")
        fresh = Engine(restarted.directory)
        with self.assertRaisesRegex(LoopError, "manual changes"):
            fresh.step(lambda *_: self.fail("unexpected model call"))
        self.assertEqual(source.read_text(), "manual edit")
        source.write_text("no")

        self.engine.configure(None, 2, None)
        proposal = {"summary": "Complete the output", "files": {"helper.txt": "yes"}}
        self.assertTrue(self.engine.step(lambda *_: proposal))
        self.assertEqual(self.engine.status()["agent_calls_today"], 2)

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_cli_adds_check_after_review_and_keeps_first_round_guard(self):
        self.config.write_text(
            json.dumps(
                {
                    "goal": "Improve the existing page",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [
                        {
                            "id": "summary",
                            "on": ["startup"],
                            "argv": [
                                "python3",
                                "-c",
                                "print('<summary>' in open('page.html').read())",
                            ],
                            "stdout": "True\n",
                        }
                    ],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        first_files = {"page.html": "<details><summary>Summary</summary></details>"}

        def first(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "summary")
            return {"summary": "Name the disclosure", "files": first_files}

        while self.engine.step(first):
            pass
        self.engine.review(1, None)
        before = self.engine.load()
        new_check = self.config.with_name("new-check.json")
        new_check.write_text(
            json.dumps(
                {
                    "id": "fallback",
                    "on": ["feedback"],
                    "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                    "stdout": "yes",
                }
            )
        )
        args = ["--state", str(self.engine.directory), "configure", "--add-check", str(new_check)]
        self.assertEqual(main(args), 0)
        after = self.engine.load()
        self.assertEqual(after["settings"]["allow"], before["settings"]["allow"])
        self.assertEqual(after["settings"]["checks"][:1], before["settings"]["checks"])
        self.assertEqual(after["rounds"], before["rounds"])
        self.assertEqual(after["calls_today"], before["calls_today"])
        with self.assertRaisesRegex(LoopError, "Duplicate check id"):
            self.engine.add_check(new_check)
        self.assertEqual(self.engine.load(), after)

        self.engine.signal("fallback-signal", "feedback", "Check the missing fallback.")

        def followup(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "fallback")
            self.assertIn("summary", context["protected_checks"])
            if context["attempts_at_this_version"] == 0:
                return {
                    "summary": "Break an older behavior",
                    "files": {
                        "page.html": "<details>Summary</details>",
                        "helper.txt": "yes",
                    },
                }
            return {"summary": "Keep the older fix", "files": {"helper.txt": "yes"}}

        while self.engine.step(followup):
            pass
        state = self.engine.load()
        self.assertEqual(state["rounds"][1]["verified_checks"], ["fallback", "summary"])
        self.assertEqual(state["calls_today"], before["calls_today"] + 2)
        self.assertEqual((self.engine.worktree / "page.html").read_text(), first_files["page.html"])
        self.assertEqual((self.repo / "helper.txt").read_text(), "no")

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_passing_committed_check_guards_a_later_signal_after_restart(self):
        self.config.write_text(json.dumps({
            "goal": "Fix fallback without hiding the existing summary",
            "allow": ["page.html", "helper.txt"],
            "checks": [
                {"id": "visible-summary", "on": ["startup"],
                 "argv": ["python3", "-c", "print('Summary' in open('page.html').read())"],
                 "stdout": "True\n"},
                {"id": "fallback", "on": ["feedback"],
                 "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                 "stdout": "yes"},
            ],
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        while self.engine.step(lambda *_: self.fail("The startup check passes as committed.")):
            pass
        original = self.engine.status()["check_evidence"]["visible-summary"]
        self.assertEqual((original["outcome"], original["after_rounds"]), ("passed", []))
        self.assertEqual(self.engine.load()["rounds"], [])
        # A trial saved by the previous package only has the successful observation.
        saved = self.engine.load()
        self.assertEqual(saved.pop("inherited_guards"), ["visible-summary"])
        self.engine.save(saved)
        self.engine = Engine(self.engine.directory)
        self.engine.signal("fix-fallback", "feedback", "Fix the fallback.")

        requests = []
        def propose(context, _timeout):
            requests.append(context)
            if len(requests) == 1:
                return {
                    "summary": "Break the summary while fixing fallback",
                    "files": {"helper.txt": "yes", "page.html": "<details>Details</details>"},
                }
            return {"summary": "Fix fallback only", "files": {"helper.txt": "yes"}}

        while self.engine.step(propose):
            pass
        rows = self.engine.load()["rounds"]
        self.assertEqual((self.engine.worktree / "page.html").read_text(), "<details>Summary</details>")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0]["protected_checks"], ["visible-summary"])
        self.assertIn("Independent check failed: visible-summary", requests[1]["previous_failure"])
        self.assertEqual(rows[0]["verified_checks"], ["fallback", "visible-summary"])

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_passing_added_check_guards_a_proposal_on_a_different_signal(self):
        config = {
            "goal": "Improve the existing page",
            "allow": ["page.html", "helper.txt"],
            "checks": [
                {
                    "id": "fallback",
                    "on": ["feedback"],
                    "argv": ["python3", "-c", "print(open('helper.txt').read(), end='')"],
                    "stdout": "yes",
                }
            ],
        }
        self.config.write_text(json.dumps(config))
        self.engine.initialize(self.repo, self.config, "HEAD")
        new_check = self.config.with_name("new-check.json")
        new_check.write_text(
            json.dumps(
                {
                    "id": "visible-summary",
                    "on": ["visibility-review"],
                    "argv": ["python3", "-c", "print('Summary' in open('page.html').read())"],
                    "stdout": "True\n",
                }
            )
        )
        self.engine.add_check(new_check)
        self.engine.signal("visibility", "visibility-review", "Verify visible summary.")
        while self.engine.step(lambda *_: self.fail("A green check must not call the model.")):
            pass
        self.assertEqual(self.engine.load()["rounds"], [])
        original = self.engine.status()["check_evidence"]["visible-summary"]
        self.assertEqual((original["outcome"], original["event"]), ("passed", "visibility"))
        self.engine.signal("fallback-request", "feedback", "Fix the fallback.")

        def propose(context, _timeout):
            self.assertEqual(context["failed_check"]["id"], "fallback")
            self.assertIn("visible-summary", context["protected_checks"])
            if context["attempts_at_this_version"] == 0:
                return {
                    "summary": "Accidentally remove the visible summary",
                    "files": {"helper.txt": "yes", "page.html": "<details>Details</details>"},
                }
            return {"summary": "Fix the fallback", "files": {"helper.txt": "yes"}}

        while self.engine.step(propose):
            pass
        state = self.engine.load()
        self.assertEqual(state["rounds"][0]["verified_checks"], ["fallback", "visible-summary"])
        repeated = self.engine.status()["check_evidence"]["visible-summary"]
        self.assertEqual((repeated["source"], repeated["event"], repeated["current_code"]),
                         ("round", "fallback-request", True))
        self.assertEqual(state["calls_today"], 2)
        self.assertIn("Summary", (self.engine.worktree / "page.html").read_text())

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_rejected_visual_area_survives_two_revision_changes(self):
        areas = {"topbar": "navigation", "sidebar": "navigation", "footer": "footer"}
        checks = [
            {
                "id": name,
                "argv": ["python3", "-c", "print(open('page.html').read(), end='')"],
                "stdout": f"<p>{name}</p>",
                "on": [name],
                "preview": ["cat", "page.html"],
                "area": area,
            }
            for name, area in areas.items()
        ]
        self.config.write_text(
            json.dumps({"goal": "Review layout", "allow": ["page.html"], "checks": checks})
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        calls = []

        def propose(context, _timeout):
            name = context["failed_check"]["id"]
            calls.append(name)
            if name == "footer":
                self.assertNotIn("Keep the existing navigation.", json.dumps(context))
            return {"summary": name, "files": {"page.html": f"<p>{name}</p>"}}

        def signal(trial, name):
            trial.signal(name, name, f"Check {name}")
            while trial.step(propose):
                pass

        signal(self.engine, "topbar")
        self.engine.review(1, "Keep the existing navigation.")
        trial = self.engine
        for revision in ("first", "second"):
            (self.repo / "helper.txt").write_text(revision)
            git(
                self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "-qam", revision,
            )
            trial = observe_revision(trial)
            self.assertIsNotNone(trial)
        signal(trial, "sidebar")
        self.assertEqual(
            calls, ["topbar"], "A rejected area must not consume another model call after handoff."
        )
        signal(trial, "footer")
        self.assertEqual(calls, ["topbar", "footer"])
        self.assertEqual([row["area"] for row in trial.load()["rounds"]], ["footer"])
        self.assertEqual(
            trial.status()["review_feedback"],
            [{
                "base": self.engine.load()["base"], "round": 1, "check": "topbar",
                "area": "navigation", "decision": "rejected", "reason": "Keep the existing navigation.",
            }],
        )

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_accepted_visual_feedback_follows_same_area_after_model_and_revision_change(self):
        checks = [
            {
                "id": name,
                "argv": ["python3", "-c", "import sys; print(sys.argv[1] in open('page.html').read())", text],
                "stdout": "True\n",
                "on": [name],
                "area": area,
                "preview": ["cat", "page.html"],
            }
            for name, area, text in (
                ("details-order", "details", "short label"),
                ("details-empty", "details", "empty state"),
                ("footer-help", "footer", "help link"),
            )
        ]
        self.config.write_text(json.dumps({
            "goal": "Keep a readable details view", "allow": ["page.html"],
            "checks": checks, "max_calls_per_day": 3,
        }))
        self.engine.initialize(self.repo, self.config, "HEAD")
        first, second, third = (
            "<details>short label</details>",
            "<details>short label: empty state</details>",
            "<details>short label: empty state</details><footer>help link</footer>",
        )
        self.engine.configure(None, None, None, model="original-model")
        self.engine.signal("first", "details-order", "Check the label.")
        while self.engine.step(lambda *_: {"summary": "Short label", "files": {"page.html": first}}):
            pass
        self.assertEqual(main([
            "--state", str(self.engine.directory), "accept", "1",
            "--reason", "Keep the short label ahead of the detail.",
        ]), 0)
        original = self.engine.load()
        self.assertEqual(original["feedback"], [])
        expected = [{
            "base": original["base"], "round": 1, "check": "details-order", "area": "details",
            "decision": "accepted", "reason": "Keep the short label ahead of the detail.",
        }]
        self.assertEqual(self.engine.status()["review_feedback"], expected)
        (self.repo / "page.html").write_text(first)
        git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "commit", "-qam", "adopt the details change")
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        self.assertEqual(main([
            "--state", str(child.directory), "configure", "--host", "pi", "--model", "new-model",
        ]), 0)
        self.assertEqual((child.status()["host"], child.status()["model"]), ("pi", "new-model"))
        self.assertNotEqual(child.load()["base"], original["base"])

        def propose(context, _timeout):
            if context["failed_check"]["id"] == "details-empty":
                self.assertEqual(context["review_feedback"], expected)
                self.assertIn("details-order", context["protected_checks"])
                return {"summary": "Empty state", "files": {"page.html": second}}
            self.assertEqual(context["review_feedback"], [])
            self.assertNotIn(expected[0]["reason"], json.dumps(context))
            return {"summary": "Help link", "files": {"page.html": third}}

        child.signal("second", "details-empty", "Check the details empty state.")
        while child.step(propose):
            pass
        self.assertEqual(main(["--state", str(child.directory), "accept", "1"]), 0)
        child.signal("third", "footer-help", "Check footer help.")
        while child.step(propose):
            pass
        self.assertEqual(child.status()["review_feedback"], expected)
        self.assertEqual(child.load()["rounds"][-1]["verified_checks"],
                         ["details-empty", "details-order", "footer-help"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_legacy_handoff_recovers_only_the_previously_rejected_area(self):
        state = {
            "rejected_checks": ["topbar"],
            "rounds": [{"status": "reviewed", "check": "footer", "area": "footer"}],
            "settings": {"checks": [{"id": "topbar", "area": "navigation"}]},
        }
        self.assertEqual(Engine.rejected_targets(state), ({"topbar"}, {"navigation"}))

        state["rejected_areas"] = ["navigation"]
        state["settings"]["checks"][0]["area"] = "sidebar"
        self.assertEqual(Engine.rejected_targets(state), ({"topbar"}, {"navigation"}))

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
    def test_review_preview_and_related_entry(self):
        main = {
            "id": "summary",
            "argv": ["python3", "-c", "print('<summary>' in open('page.html').read())"],
            "stdout": "True\n",
            "on": ["startup"],
            "edit_paths": ["page.html"],
            "related": ["form-navigation", "preserved"],
            "preview": ["cat", "page.html"],
            "area": "details",
        }
        other = {
            "id": "form-navigation",
            "argv": ["python3", "-c", "print('yes' in open('helper.txt').read().splitlines())"],
            "stdout": "True\n",
            "on": ["other-event"],
            "edit_paths": ["helper.txt"],
        }
        preserved = {
            **other,
            "id": "preserved",
            "argv": ["python3", "-c", "print('no' in open('helper.txt').read().splitlines())"],
        }
        self.config.write_text(
            json.dumps(
                {
                    "goal": "usable details",
                    "allow": ["page.html", "helper.txt"],
                    "checks": [main, other, preserved],
                }
            )
        )
        self.engine.initialize(self.repo, self.config, "HEAD")
        calls = []
        lessons_by_check = {}

        def propose(c, _timeout):
            name = c["failed_check"]["id"]
            calls.append(name)
            lessons_by_check[name] = {lesson["id"] for lesson in c["maintenance_lessons"]}
            self.assertEqual("hold-narrowed-preview" in lessons_by_check[name], name == "summary")
            return {
                "summary": name,
                "files": {"page.html": "<details><summary>Summary</summary>Detail</details>"}
                if name == "summary"
                else {"helper.txt": "no\nyes"},
            }

        self.assertTrue(self.engine.step(propose))

        def regress(context, _timeout):
            self.assertEqual(context["signal"]["kind"], "related")
            self.assertEqual(context["failed_check"]["id"], "form-navigation")
            self.assertEqual(context["protected_checks"], ["preserved", "summary"])
            return {"summary": "Repair the missing line", "files": {"helper.txt": "yes"}}

        self.assertTrue(self.engine.step(regress))
        self.assertEqual((self.engine.worktree / "helper.txt").read_text(), "no")
        self.assertIn(
            "Independent check failed: preserved", self.engine.status()["latest_attempts"][0]
        )
        while self.engine.step(propose):
            pass
        self.assertEqual(calls, ["summary", "form-navigation"])
        self.assertNotIn("hold-hidden-fragment-destination", lessons_by_check["summary"])
        self.assertIn("hold-hidden-fragment-destination", lessons_by_check["form-navigation"])
        page = self.engine.preview(1).read_text()
        self.assertIn('title="Before"', page)
        self.assertIn('title="Proposed"', page)
        self.assertEqual(page.count("<iframe sandbox"), 2)
        self.assertEqual(
            self.engine.load()["rounds"][1]["verified_checks"], ["form-navigation", "preserved", "summary"]
        )
        self.engine.review(1, "Keep the layout.")
        self.assertEqual(self.engine.load()["rounds"][0]["status"], "rejected")
        self.assertIn("Keep the layout.", self.engine.status()["feedback"])
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
