import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.agent import CommandProposer, Proposal, apply_edits, validated_proposal
from self_improve.cli import main
from self_improve.delivery import export_reviewed
from self_improve.engine import Engine, contract_digest, proposal_changes, validate_settings
from self_improve.local_budget import LocalAdmissionError, LocalBudgetError
from self_improve.project import LoopError, git, replay_changes, safe_path, snapshot
from self_improve.sandbox import ProbeResult, SandboxError, run_probe
from self_improve.updates import observe_revision

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "report"


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires a supported verification sandbox")
class TrialTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name).resolve()
        self.repo = directory / "project"
        shutil.copytree(EXAMPLE / "project", self.repo)
        (self.repo / "other.py").write_text("VALUE = 1\n")
        git(self.repo, "init", "-q")
        git(self.repo, "add", ".")
        git(
            self.repo,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "test baseline",
        )
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.engine = Engine(directory / "trial")
        self.config = directory / "config.json"
        config = json.loads((EXAMPLE / "config.json").read_text())
        config["allow"].append(
            "probe.py"
        )  # Direct verifier sources are protected even when included.
        config["allow"].append("other.py")
        config["checks"][0]["edit_paths"] = ["report.py", "probe.py"]
        self.config.write_text(json.dumps(config))
        self.engine.initialize(self.repo, self.config, "HEAD")
        self.requests: list[str] = []

    def proposer(self, context: dict[str, object], timeout: float) -> Proposal:
        del timeout
        name = context["failed_check"]["id"]
        self.requests.append(name)
        self.assertNotIn("probe.py", context["sources"])
        source = context["sources"]["report.py"]
        if name == "normal":
            content = source.replace('("amount", "customer")', '("customer", "amount")')
        else:
            self.assertEqual(context["protected_checks"], ["normal"])
            content = source.replace(
                'f"{request_id}-{attempt}.csv"', 'f"{request_id}.csv"'
            ).replace(
                "    with artifact.open",
                "    if artifact.exists():\n        return artifact\n    with artifact.open",
            )
        return {"summary": name, "files": {"report.py": content}}

    def drain(self, propose=None) -> None:
        for _ in range(12):
            if not self.engine.step(propose or self.proposer):
                return
        self.fail("controller did not reach a waiting point")

    def assert_original_untouched(self) -> None:
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(git(self.repo, "remote"), "")
        self.assertEqual(git(self.engine.worktree, "rev-parse", "HEAD"), self.base)

    def test_busy_model_does_not_consume_a_call_or_the_queued_signal(self) -> None:
        with (
            patch("self_improve.engine.monotonic", return_value=2),
            patch.object(self, "proposer", side_effect=LocalAdmissionError("occupied")),
        ):
            self.assertFalse(self.engine.step(self.proposer))
        state = self.engine.load()
        self.assertEqual(state["calls_today"], 0)
        self.assertFalse(state["failures"])
        self.assertNotIn("startup", state["processed"])
        with patch("self_improve.engine.monotonic", return_value=13):
            self.drain()
        self.assertEqual(self.engine.status()["agent_calls_today"], 1)
        self.assertEqual(len(self.engine.load()["rounds"]), 1)

    def test_busy_check_with_optional_exit_does_not_consume_the_signal(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["inconclusive_exit"] = 77
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)
        with patch.object(self.engine, "check", side_effect=LocalAdmissionError("occupied")):
            self.assertFalse(self.engine.step(self.proposer))
        self.assertNotIn("startup", self.engine.load()["processed"])
        self.assertIn("Waiting for local resources", self.engine.load()["activity"])

    def test_resource_abort_on_optional_check_pauses_without_consuming_signal(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["inconclusive_exit"] = 77
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)
        with patch.object(self.engine, "check", side_effect=LocalBudgetError("disk limit")):
            self.assertFalse(self.engine.step(self.proposer))
        state = self.engine.load()
        self.assertNotIn("startup", state["processed"])
        self.assertIn("disk limit", state["pause_reason"])

    def test_initial_pytest_recovery_retries_after_resource_contention(self) -> None:
        state = self.engine.load()
        with (
            patch("self_improve.engine.recover_initial_pytest", side_effect=[LocalAdmissionError("occupied"), False]) as recover,
            patch("self_improve.engine.reverify_pytest", return_value=(set(), False)),
        ):
            with self.assertRaisesRegex(LocalAdmissionError, "occupied"):
                self.engine._prepare_pytest_runtime(state)
            self.engine._prepare_pytest_runtime(state)
            self.engine._prepare_pytest_runtime(state)
        self.assertEqual(recover.call_count, 2)

    def test_initial_entry_discovery_retries_after_resource_contention(self) -> None:
        state = self.engine.load()
        discovered = state["settings"].copy()
        state["selected_entry"] = "report.py"
        state["auto_discovery"] = True
        state["settings"]["checks"] = []
        with (
            patch("self_improve.engine._initial_settings", return_value=(discovered, "")),
            patch.object(self.engine, "_freeze_first_checks", side_effect=[LocalAdmissionError("occupied"), None]) as freeze,
        ):
            with self.assertRaisesRegex(LocalAdmissionError, "occupied"):
                self.engine._retry_entry_discovery(state)
            self.engine._retry_entry_discovery(state)
            self.engine._retry_entry_discovery(state)
        self.assertEqual(freeze.call_count, 2)

    def test_loopback_is_a_frozen_command_requirement(self) -> None:
        raw = json.loads(self.config.read_text())
        command = raw["checks"][0]
        ordinary = validate_settings(raw)
        command["requires_loopback"] = False
        self.assertEqual(validate_settings(raw), ordinary)
        command["requires_loopback"] = True
        required = validate_settings(raw)
        self.assertTrue(required["checks"][0]["requires_loopback"])
        self.assertEqual(required["checks"][0]["inconclusive_exit"], 77)
        self.assertNotEqual(contract_digest(required), contract_digest(ordinary))
        command["requires_loopback"] = 1
        with self.assertRaisesRegex(LoopError, "boolean requires_loopback"):
            validate_settings(raw)
        command.update(requires_loopback=True, platform={"kind": "pytest", "test": "test_report.py"})
        with self.assertRaisesRegex(LoopError, "only for a command verifier"):
            validate_settings(raw)

    def test_committed_links_are_readable_in_verification_and_kept_in_export(self) -> None:
        (self.repo / "check-entry.py").symlink_to("probe.py")
        (self.repo / "docs-link.py").symlink_to("other.py")
        git(self.repo, "add", "check-entry.py", "docs-link.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "add verification link",
        )
        self.base = git(self.repo, "rev-parse", "HEAD")
        config = json.loads(self.config.read_text())
        config["allow"].append("docs-link.py")
        check = config["checks"][0]
        check["argv"][1] = "check-entry.py"
        check["edit_paths"].append("docs-link.py")
        self.config.write_text(json.dumps(config))
        self.engine = Engine(self.repo.parent / "linked-trial")
        self.engine.initialize(self.repo, self.config, "HEAD")

        def propose(context, timeout):
            self.assertNotIn("docs-link.py", context["sources"])
            return self.proposer(context, timeout)

        self.drain(propose)
        self.assertEqual(self.requests, ["normal"])
        self.engine.review(1, None)
        result = export_reviewed(self.engine, self.repo.parent / "linked-export")
        self.assertEqual((result / "check-entry.py").readlink(), Path("probe.py"))
        self.assertEqual((result / "docs-link.py").readlink(), Path("other.py"))
        self.assert_original_untouched()

    def test_snapshot_rejects_external_and_uncommitted_links(self) -> None:
        external = self.repo.parent / "external.txt"
        external.write_text("outside the project\n")
        link = self.repo / "report.py"
        link.unlink()
        link.symlink_to("../external.txt")
        with (
            self.assertRaisesRegex(LoopError, "outside the trial's editable scope"),
            snapshot(self.repo, {"report.py"}),
        ):
            self.fail("uncommitted link was copied")

        git(self.repo, "add", "report.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "add external link",
        )
        with (
            self.assertRaisesRegex(LoopError, "outside the project"),
            snapshot(self.repo, {"report.py"}),
        ):
            self.fail("out-of-project link was copied")
        self.assertEqual(external.read_text(), "outside the project\n")

    def test_both_paths_retain_previous_behavior_and_do_not_commit(self) -> None:
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.engine.signal("normal-path", "report.normal", "normal run")
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertTrue(self.engine.signal("retry-path", "report.retry", "duplicate file"))
        self.assertFalse(self.engine.signal("retry-path", "report.retry", "duplicate file"))
        self.engine = Engine(self.engine.directory)  # New controller, same persisted trial.
        self.drain()
        self.assertEqual(self.requests, ["normal", "retry"])
        self.assertEqual(self.engine.load()["rounds"][1]["verified_checks"], ["normal", "retry"])
        self.engine.signal("retry-again", "report.retry", "repeat after the fix")
        self.drain()
        self.assertEqual(self.requests, ["normal", "retry"])
        self.assert_original_untouched()

    def test_missing_host_keeps_reproduced_failure_queued_without_a_model_call(self) -> None:
        propose = CommandProposer("pi", self.proposer)
        with patch("self_improve.agent.shutil") as host_tools:
            host_tools.which.return_value = None
            self.drain(propose)
            waiting = self.engine.status()
            self.assertIn("Waiting for proposal host 'pi'", waiting["activity"])
            self.assertEqual(waiting["agent_calls_today"], 0)
            self.assertEqual(waiting["pending_signals"], 1)
            self.assertEqual(waiting["latest_attempts"], [])
            self.assertEqual(self.requests, [])

            self.engine = Engine(self.engine.directory)
            held_state = self.engine.load()
            with patch.object(self.engine, "check", wraps=self.engine.check) as verify:
                self.assertFalse(self.engine.ready_signals(propose))
                self.assertEqual(self.engine.load(), held_state)
                for _ in range(4):
                    self.assertFalse(self.engine.step(propose))
                verify.assert_not_called()

            host_tools.which.return_value = "/example/pi"
            self.assertTrue(self.engine.ready_signals(propose))
            self.drain(propose)
            finished = self.engine.status()
            self.assertEqual(finished["agent_calls_today"], 1)
            self.assertEqual(finished["pending_signals"], 0)
            self.assertEqual(finished["rounds"][0]["verified_checks"], ["normal"])
            self.assertEqual(self.requests, ["normal"])

            host_tools.which.return_value = None
            self.engine.signal("healthy", "report.normal", "One correct report.")
            self.drain(propose)
            self.assertEqual(self.engine.status()["agent_calls_today"], 1)
            self.assertEqual(self.engine.status()["pending_signals"], 0)

    def test_exactly_scoped_large_source_survives_review_and_a_new_revision(self) -> None:
        # Multibyte padding distinguishes the file byte limit from its character count.
        report = self.repo / "report.py"
        original = report.read_text() + "# " + ("图" * 65_000) + "\n"
        report.write_text(original, encoding="utf-8")
        git(self.repo, "add", "--", "report.py")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Add a large report service",
        )
        config = json.loads(self.config.read_text())
        config["checks"][0]["edit_paths"] = ["report.py"]
        self.config.write_text(json.dumps(config))
        engine = Engine(self.repo.parent / "large-trial")
        engine.initialize(self.repo, self.config, "HEAD")

        def exact_edit(context, _timeout):
            self.assertEqual(context["sources"], {"report.py": original})
            self.requests.append(context["failed_check"]["id"])
            return validated_proposal(context, {
                "summary": "Repair report headers",
                "edits": [{
                    "path": "report.py",
                    "old": '("amount", "customer")',
                    "new": '("customer", "amount")',
                }],
            })

        self.engine = engine
        self.drain(exact_edit)
        self.assertEqual(self.requests, ["normal"])
        engine.review(1, None)
        original_head = git(self.repo, "rev-parse", "HEAD")
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Same source",
        )
        successor = observe_revision(engine)
        self.assertIsNotNone(successor)
        self.assertEqual(successor.load()["rounds"][0]["status"], "reviewed")
        target = export_reviewed(successor, self.repo.parent / "large-export")
        self.assertEqual(
            (target / "report.py").read_text(encoding="utf-8"),
            original.replace('("amount", "customer")', '("customer", "amount")'),
        )
        self.assertNotEqual(git(self.repo, "rev-parse", "HEAD"), original_head)
        self.assertEqual(report.read_text(encoding="utf-8"), original)

    def test_large_source_budget_preserves_other_scope_and_file_limits(self) -> None:
        settings = self.engine.load()["settings"]
        check = settings["checks"][0]
        file = self.repo / "report.py"
        file.write_text("a" * 195_000)
        for edit_paths in (["report.py", "other.py"], ["report.*"]):
            with self.subTest(edit_paths=edit_paths), self.assertRaisesRegex(
                LoopError, "small UTF-8 source file",
            ):
                Engine.sources(self.repo, {"report.py"}, settings, {**check, "edit_paths": edit_paths})
        exact = {**check, "edit_paths": ["report.py"]}
        file.write_text("a" * 250_001)
        with self.assertRaisesRegex(LoopError, "small UTF-8 source file"):
            Engine.sources(self.repo, {"report.py"}, settings, exact)
        file.write_text("a")
        with self.assertRaisesRegex(LoopError, "small UTF-8|size limit"):
            proposal_changes(
                self.repo, {"summary": "grow a small file", "files": {"report.py": "b" * 128_001}},
                settings, exact,
            )

    def test_reject_replay_cannot_make_an_unscoped_small_source_large(self) -> None:
        article = "article.txt"
        padding = "x" * 16_000
        extension = "y" * 19_000
        spacer = "\n".join(f"Unchanged line {i}" for i in range(10))
        original = f"old header\n{padding}\n{spacer}\n{'a' * 103_000}\nold footer\n"
        (self.repo / article).write_text(original)
        git(self.repo, "add", "--", article)
        git(
            self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Add the article",
        )
        self.config.write_text(json.dumps({
            "goal": "Check two independent document edits",
            "allow": [article],
            "checks": [
                {
                    "id": part, "on": [event],
                    "argv": [
                        "python3", "-c",
                        f"from pathlib import Path; print('new {part}' in Path('{article}').read_text())",
                    ],
                    "stdout": "True\n",
                }
                for part, event in (("header", "startup"), ("footer", "footer"))
            ],
        }))
        self.engine = Engine(self.repo.parent / "article-trial")
        self.engine.initialize(self.repo, self.config, "HEAD")

        def edit(context, _timeout):
            source = context["sources"][article]
            if context["failed_check"]["id"] == "header":
                source = source.replace(f"old header\n{padding}", "new header")
            else:
                source = source.replace("old footer", f"new footer\n{extension}")
            return {"summary": "Edit the article", "files": {article: source}}

        self.drain(edit)
        self.engine.signal("article-footer", "footer", "The old footer is still present")
        self.drain(edit)
        self.assertEqual([row["status"] for row in self.engine.load()["rounds"]], ["pending", "pending"])
        self.engine.review(1, "Keep the original introduction.")
        rejected, replay = self.engine.load()["rounds"]
        self.assertEqual((rejected["status"], replay["status"]), ("rejected", "blocked"))
        self.assertEqual(replay["replay_failure"], {"reason": "source-changed", "paths": [article]})
        self.assertEqual((self.engine.worktree / article).read_text(), original)

    def test_cli_rechecks_reviewed_rounds_on_export_after_a_background_restart(self) -> None:
        def cli(*args: str) -> str:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["--state", str(self.engine.directory), *args]), 0)
            return out.getvalue()

        with patch("self_improve.cli.host_proposer", return_value=self.proposer):
            cli("run")
            cli("signal", "retry", "report.retry", "duplicate file")
            cli("run")
        self.assertEqual(self.requests, ["normal", "retry"])
        subprocess.run(
            [sys.executable, "-m", "self_improve", "--state", str(self.engine.directory), "start"],
            check=True, capture_output=True, text=True,
        )
        try:
            self.assertTrue(json.loads(cli("status"))["background_running"])
        finally:
            cli("stop")
            deadline = time.monotonic() + 8
            while self.engine.running() and time.monotonic() < deadline:
                time.sleep(0.1)
        status = json.loads(cli("status"))
        self.assertFalse(status["background_running"])
        self.assertEqual(status["agent_calls_today"], 2)
        self.assertEqual(status["rounds"][1]["verified_checks"], ["normal", "retry"])
        cli("accept", "1")
        cli("accept", "2")
        exported = self.engine.directory.parent / "reviewed"
        cli("export", str(exported))
        self.assertEqual(git(exported, "rev-list", "--count", f"{self.base.strip()}..HEAD").strip(), "2")
        self.assertEqual(git(exported, "remote"), "")
    def test_review_reads_one_round_even_after_the_same_file_changes_again(self) -> None:
        config = json.loads(self.config.read_text())
        config["checks"][0]["related"] = ["retry"]
        self.config.write_text(json.dumps(config))
        self.engine = Engine(self.engine.directory.parent / "related-trial")
        self.engine.initialize(self.repo, self.config, "HEAD")
        self.drain()
        first = self.engine.load()["rounds"][0]["changes"][0]["after"]
        self.assertEqual(self.engine.review_evidence(2)["signal"]["checks"], ["retry"])
        state = self.engine.load()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["--state", str(self.engine.directory), "review", "1"]), 0)
        evidence = json.loads(output.getvalue())
        self.assertEqual(evidence["changes"], [{
            "path": "report.py", "before": (self.repo / "report.py").read_text(), "after": first
        }])
        self.assertNotEqual(first, (self.engine.worktree / "report.py").read_text())
        self.assertEqual(evidence["verification"], state["rounds"][0]["verification"])
        self.assertEqual(evidence["number"], 1)
        self.assertEqual(self.engine.load(), state)
        state["rounds"][1].pop("verification")
        state["rounds"][1].pop("signal")
        state["rounds"][1].pop("proposer", None)
        self.engine.save(state)
        archived = self.engine.review_evidence(2)
        self.assertEqual(archived["missing_check_outputs"], ["normal", "retry"])
        self.assertIsNone(archived["signal"])
        self.assertIsNone(archived["proposer"])

    def test_second_round_rejects_one_report_that_overwrites_the_first_write(self) -> None:
        self.drain()
        report = self.engine.worktree / "report.py"
        first_round = report.read_text()
        overwrites_report = first_round.replace(
            'f"{request_id}-{attempt}.csv"', 'f"{request_id}.csv"'
        )
        with snapshot(self.engine.worktree, {"report.py", "probe.py"}) as baseline:
            (baseline / "report.py").write_text(overwrites_report)
            observation = run_probe(baseline, ("python3", "probe.py", "observe-retry"), "", 20)
        self.assertEqual(observation.returncode, 0, observation.stderr)
        self.assertIn("Retry rewrote the report already saved", json.loads(observation.stdout)["message"])

        self.engine.signal("overwrite", "report.retry", "Retry must preserve the first written report.")
        self.assertTrue(self.engine.step(lambda *_: {
            "summary": "Use one filename but write twice",
            "files": {"report.py": overwrites_report},
        }))
        status = self.engine.status()
        self.assertEqual(len(status["rounds"]), 1)
        self.assertIn("retry overwrote the report already saved", status["latest_attempts"][0])
        self.assertEqual(report.read_text(), first_round)

        self.drain()
        self.assertEqual(self.engine.load()["rounds"][1]["verified_checks"], ["normal", "retry"])
        self.assert_original_untouched()

    def test_rejected_candidate_evidence_survives_restart_and_reaches_next_attempt(self) -> None:
        marker = "# Unsuccessful report proposal"
        summary = "Keep the wrong header and change only the sample data."
        output_tail = "Report has the wrong column order."
        error_tail = "Expected customer before amount."
        original_check = Engine.check

        def verbose_failed_candidate(root, check, settings):
            result = original_check(root, check, settings)
            if marker in (root / "report.py").read_text() and result.returncode:
                return ProbeResult(result.returncode, "x" * 5200 + output_tail, "y" * 5200 + error_tail)
            return result

        def initial_proposal(context, _timeout):
            source = context["sources"]["report.py"]
            return {"summary": summary, "files": {"report.py": source + "\n" + marker + "\n"}}

        with patch.object(Engine, "check", side_effect=verbose_failed_candidate):
            self.assertTrue(self.engine.step(initial_proposal))
        self.engine = Engine(self.engine.directory)
        recent = self.engine.status()["latest_attempts"][-1]
        self.assertIn("Independent check failed: normal", recent)
        for detail in (output_tail, error_tail, summary):
            self.assertIn(detail, recent)
        self.assertLess(len(recent), 4000)
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")

        def followup(context, timeout):
            self.assertEqual(context["previous_failure"], recent)
            self.assertNotIn(marker, context["sources"]["report.py"])
            return self.proposer(context, timeout)

        self.drain(followup)
        self.assertEqual(self.requests, ["normal"])
        self.assertEqual(self.engine.status()["rounds"][0]["verified_checks"], ["normal"])
        self.assert_original_untouched()

    def test_verifier_write_is_rejected_and_the_candidate_cools_down(self) -> None:
        def only_modify_verifier(context: dict[str, object], timeout: float) -> Proposal:
            self.requests.append("normal")
            return {"summary": "invalid", "files": {"probe.py": 'print("OK")\n'}}

        self.drain(only_modify_verifier)
        self.engine.signal("old-evidence", "report.normal", "repeated outcome")
        self.drain(only_modify_verifier)
        self.assertEqual(self.requests, ["normal", "normal"])
        self.assertEqual(self.engine.load()["rounds"], [])
        self.assertIn("unapproved path", self.engine.status()["latest_attempts"][0])
        self.assert_original_untouched()

    def test_restart_materializes_a_verified_pending_write(self) -> None:
        # Interruption after the journal is saved and before the worktree is visibly updated.
        real_recover = self.engine.recover

        def interrupt(state):
            if state["pending_write"]:
                raise InterruptedError("simulated interruption")
            real_recover(state)

        with patch.object(self.engine, "recover", interrupt), self.assertRaises(InterruptedError):
            self.engine.step(self.proposer)
        self.assertEqual(len(self.engine.load()["rounds"]), 1)
        self.engine = Engine(self.engine.directory)
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertIn('("customer", "amount")', (self.engine.worktree / "report.py").read_text())
        self.assert_original_untouched()

    def test_restart_before_verification_reuses_returned_proposal(self) -> None:
        self.engine.configure(None, None, None, host="omp", model="first-model")
        first = CommandProposer("omp", self.proposer, "first-model")
        with (
            patch("self_improve.engine.missing_proposal_host", return_value=None),
            patch.object(self.engine, "verify_proposal", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.engine.step(first)
        self.assertIn("verifying", self.engine.load())
        self.assertEqual(self.requests, ["normal"])

        self.engine = Engine(self.engine.directory)
        self.engine.configure(None, None, None, host="codex", model="second-model")
        next_proposer = CommandProposer("codex", self.proposer, "second-model")
        with patch("self_improve.engine.missing_proposal_host", return_value=None):
            self.drain(next_proposer)
            self.assertEqual(self.requests, ["normal"])
            self.assertNotIn("verifying", self.engine.load())
            self.assertTrue(self.engine.signal("retry-path", "report.retry", "duplicate file"))
            self.drain(next_proposer)

        self.assertEqual(self.requests, ["normal", "retry"])
        self.assertEqual(
            self.engine.review_evidence(1)["proposer"], {"host": "omp", "model": "first-model"}
        )
        self.assertEqual(
            self.engine.review_evidence(2)["proposer"], {"host": "codex", "model": "second-model"}
        )
        self.assert_original_untouched()

    def test_restart_before_path_validation_reuses_received_proposal(self) -> None:
        with (
            patch("self_improve.engine.proposal_changes", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.engine.step(self.proposer)
        self.assertEqual(self.requests, ["normal"])
        self.assertEqual(self.engine.load()["calls_today"], 1)
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")

        self.engine = Engine(self.engine.directory)
        self.drain()
        state = self.engine.load()
        self.assertEqual(self.requests, ["normal"])
        self.assertEqual(state["calls_today"], 1)
        self.assertEqual(state["rounds"][0]["verified_checks"], ["normal"])
        self.assertNotIn("verifying", state)
        self.assert_original_untouched()

    def test_malformed_proposal_text_records_failure_and_allows_retry(self) -> None:
        def malformed_proposal(context: dict[str, object], timeout: float) -> Proposal:
            del timeout
            data = json.loads(r'''{
                "summary": "Invalid edit",
                "edits": [{"path": "report.py", "old": "def export_report(", "new": "\ud800"}]
            }''')
            return validated_proposal(context, data)

        self.assertTrue(self.engine.step(malformed_proposal))
        state = self.engine.load()
        self.assertNotIn("verifying", state)
        self.assertEqual(state["rounds"], [])
        self.assertEqual(state["calls_today"], 1)
        self.assertIn("UTF-8", self.engine.status()["latest_attempts"][0])
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")

        self.engine = Engine(self.engine.directory)
        self.drain()
        self.assertEqual(self.requests, ["normal"])
        self.assertEqual(self.engine.load()["rounds"][0]["verified_checks"], ["normal"])
        self.assert_original_untouched()

    def test_recovered_proposal_still_rejects_a_frozen_verifier_edit(self) -> None:
        def change_verifier(_context, _timeout):
            return {"summary": "Change the verifier", "files": {"probe.py": "pass\n"}}

        with (
            patch("self_improve.engine.proposal_changes", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.engine.step(change_verifier)
        self.engine = Engine(self.engine.directory)
        self.assertTrue(self.engine.step(lambda *_: self.fail("Use the journaled proposal.")))
        status = self.engine.status()
        self.assertEqual(status["rounds"], [])
        self.assertEqual(status["agent_calls_today"], 1)
        self.assertIn("unapproved path: probe.py", status["latest_attempts"][0])
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")

    def test_changes_outside_check_scope_are_rejected(self) -> None:
        def unrelated_patch(context: dict[str, object], timeout: float) -> Proposal:
            self.assertNotIn("other.py", context["sources"])
            proposal = self.proposer(context, timeout)
            proposal["files"]["other.py"] = "VALUE = 2\n"
            return proposal

        self.drain(unrelated_patch)
        self.assertEqual(self.engine.load()["rounds"], [])
        self.assertEqual((self.engine.worktree / "other.py").read_text(), "VALUE = 1\n")
        self.assertIn("unapproved path: other.py", self.engine.status()["latest_attempts"][0])

    def test_preserve_passing_active_checks_in_the_same_round(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["edit_paths"].append("other.py")
        body = "from pathlib import Path; print(Path('other.py').read_text(), end='')"
        state["settings"]["checks"].extend(
            [
                {
                    "id": "existing",
                    "argv": ["python3", "-c", body],
                    "stdout": "VALUE = 1\n",
                    "stdin": "",
                    "on": ["startup"],
                },
                {
                    "id": "dormant",
                    "argv": ["unavailable-probe"],
                    "stdout": "OK\n",
                    "stdin": "",
                    "on": ["another-event"],
                },
            ]
        )
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)

        def repair(context: dict[str, object], timeout: float) -> Proposal:
            self.assertEqual(context["protected_checks"], ["existing"])
            proposal = self.proposer(context, timeout)
            if len(self.requests) == 1:
                proposal["files"]["other.py"] = "VALUE = 2\n"
            return proposal

        self.drain(repair)
        state = self.engine.load()
        self.assertEqual(self.requests, ["normal", "normal"])
        self.assertEqual(state["rounds"][0]["verified_checks"], ["existing", "normal"])
        self.assertIn(
            "Independent check failed: existing", self.engine.status()["latest_attempts"][0]
        )
        self.assertEqual((self.engine.worktree / "other.py").read_text(), "VALUE = 1\n")

    def test_reject_rechecks_signal_scoped_checks_absent_from_legacy_round(self) -> None:
        state = self.engine.load()
        body = "from pathlib import Path as P; "
        scenarios = [
            ("policy", "startup", "P('other.py').read_text() == 'VALUE = 2\\n'"),
            (
                "existing",
                "release",
                (
                    "P('other.py').read_text() == 'VALUE = 2\\n' or "
                    "not P('report.py').read_text().endswith('# retry disabled\\n')"
                ),
            ),
            ("export", "release", "P('report.py').read_text().endswith('# retry disabled\\n')"),
        ]
        state["settings"]["checks"] = [
            {
                "id": name,
                "argv": ["python3", "-c", body + f"print({condition})"],
                "stdout": "True\n",
                "stdin": "",
                "on": [signal],
            }
            for name, signal, condition in scenarios
        ]
        state["contract_sha256"] = contract_digest(state["settings"])
        self.engine.save(state)

        def repair(context: dict[str, object], _timeout: float) -> Proposal:
            if context["failed_check"]["id"] == "policy":
                return {"summary": "policy", "files": {"other.py": "VALUE = 2\n"}}
            return {
                "summary": "export",
                "files": {
                    "report.py": context["sources"]["report.py"] + "# retry disabled\n",
                },
            }

        self.drain(repair)
        self.engine.signal("export-observed", "release", "Export behavior changed.")
        self.drain(repair)
        state = self.engine.load()
        self.assertEqual(state["rounds"][1]["verified_checks"], ["existing", "export", "policy"])
        state["rounds"][1]["verified_checks"].remove("existing")  # v0.1.1 omitted this check.
        self.engine.save(state)

        self.engine.review(1, "Keep the original policy.")
        self.assertEqual(
            [row["status"] for row in self.engine.load()["rounds"]], ["rejected", "blocked"]
        )
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")
        self.assert_original_untouched()
        reopened = Engine(self.engine.directory).status()
        failure = reopened["rounds"][1]["replay_failure"]
        self.assertEqual(failure["reason"], "check-failed")
        self.assertEqual(failure["check"], "existing")
        self.assertIn("stdout: False", failure["observed"])
        self.assert_replay_summary("2. Check failed: existing")


    def test_two_overlapping_guard_regressions_pause_across_restart(self) -> None:
        self.drain()
        self.engine.signal("retry-round", "report.retry", "Retry duplicated an export")

        def break_guard(context, timeout):
            proposal = self.proposer(context, timeout)
            proposal["files"]["report.py"] = proposal["files"]["report.py"].replace(
                '("customer", "amount")', '("amount", "customer")'
            )
            return proposal

        self.drain(break_guard)
        self.assertEqual(self.requests, ["normal", "retry", "retry"])
        self.assertTrue(self.engine.status()["pause_reason"])
        self.engine = Engine(self.engine.directory)
        self.drain(break_guard)
        self.assertEqual(len(self.requests), 3)
        self.engine.resume()
        self.drain()
        self.assertEqual(len(self.engine.load()["rounds"]), 2)
        self.assertFalse(self.engine.status()["pause_reason"])
        self.assert_original_untouched()

    def test_changed_verifier_is_detected_before_running(self) -> None:
        state = self.engine.load()
        state["settings"]["checks"][0]["stdout"] = "accept anything"
        self.engine.save(state)
        with self.assertRaisesRegex(LoopError, "frozen verification"):
            self.engine.step(self.proposer)
        self.assertFalse(self.requests)

    def test_rejecting_a_round_blocks_a_dependent_trial_change(self) -> None:
        self.drain()
        self.engine.signal("retry-path", "report.retry", "duplicate file")
        self.drain()
        self.engine.review(1, "Keep the original schema for now.")
        self.assertEqual(
            [row["status"] for row in self.engine.load()["rounds"]], ["rejected", "blocked"]
        )
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")
        self.assert_original_untouched()
        reopened = Engine(self.engine.directory).status()
        failure = reopened["rounds"][1]["replay_failure"]
        self.assertEqual(failure["reason"], "check-failed")
        self.assertEqual(failure["check"], "retry")
        self.assertIn("incorrect report rows", failure["observed"])
        self.assert_replay_summary("2. Check failed: retry")

    def independent_visual_rounds(self, footer_preview: list[str]) -> str:
        original = (
            "<h1>Original title</h1>\n"
            "<p>Inventory</p>\n<p>Price</p>\n<p>Delivery</p>\n<p>Contact</p>\n"
            "<footer>Original footer</footer>\n"
        )
        (self.repo / "page.html").write_text(original)
        git(self.repo, "add", "page.html")
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "add review page")
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.config.write_text(json.dumps({
            "goal": "Improve headings and footer text independently.",
            "allow": ["page.html"],
            "checks": [
                {
                    "id": area, "area": area, "on": [event],
                    "argv": [
                        "python3", "-c",
                        f"from pathlib import Path; print({text!r} in Path('page.html').read_text())",
                    ],
                    "stdout": "True\n",
                    "preview": preview,
                }
                for area, event, text, preview in (
                    ("heading", "startup", "Changed title", ["cat", "page.html"]),
                    ("footer", "footer-feedback", "Changed footer", footer_preview),
                )
            ],
        }))
        self.engine = Engine(self.repo.parent / "visual-same-file")
        self.engine.initialize(self.repo, self.config, "HEAD")

        def propose(context, _timeout):
            part = "title" if context["failed_check"]["id"] == "heading" else "footer"
            source = context["sources"]["page.html"]
            return {"summary": part, "files": {"page.html": source.replace(f"Original {part}", f"Changed {part}")}}

        self.drain(propose)
        self.engine.signal("footer-feedback", "footer-feedback", "Clarify the footer.")
        self.drain(propose)
        self.engine.review(2, None, accept_reason="Keep this footer treatment.")
        return original

    def test_reject_requires_new_review_when_a_retained_visual_preview_changes(self) -> None:
        original = self.independent_visual_rounds(["cat", "page.html"])
        self.assertIn("Changed title", self.engine.preview(2).read_text())
        self.engine.review(1, "Keep the original page title.")
        expected = original.replace("Original footer", "Changed footer")
        state = self.engine.load()
        row = state["rounds"][1]
        self.assertEqual(row["status"], "pending")
        self.assertEqual([note["decision"] for note in state["review_feedback"]], ["rejected"])
        self.assertEqual(row["changes"], [{"path": "page.html", "before": original, "after": expected}])
        self.assertEqual(row["verified_checks"], ["footer"])
        comparison = self.engine.preview(2).read_text()
        self.assertIn("Original title", comparison)
        self.assertIn("Changed footer", comparison)
        self.assertNotIn("Changed title", comparison)
        self.assertEqual((self.engine.worktree / "page.html").read_text(), expected)
        with self.assertRaisesRegex(LoopError, "There are no reviewed rounds to export"):
            export_reviewed(self.engine, self.repo.parent / "unapproved-export")
        self.engine.review(2, None)
        destination = export_reviewed(self.engine, self.repo.parent / "replayed-export")
        self.assertEqual((destination / "page.html").read_text(), expected)
        self.assert_original_untouched()

    def test_reject_preserves_review_when_a_retained_visual_preview_is_unchanged(self) -> None:
        original = self.independent_visual_rounds([
            "python3", "-c", "from pathlib import Path; print(Path('page.html').read_text().splitlines()[-1])",
        ])
        before = self.engine.preview(2).read_text()
        self.store_v034_preview()
        self.engine.review(1, "Keep the original page title.")
        state = self.engine.load()
        self.assertEqual(state["rounds"][1]["status"], "reviewed")
        self.assertEqual(self.engine.preview(2).read_text(), before)
        self.assertEqual([note["decision"] for note in state["review_feedback"]], ["accepted", "rejected"])
        destination = export_reviewed(self.engine, self.repo.parent / "unchanged-preview-export")
        self.assertEqual((destination / "page.html").read_text(), original.replace("Original footer", "Changed footer"))
        self.assert_original_untouched()

    def store_v034_preview(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "review-v034.html"
        style = fixture.read_text().split("<style>", 1)[1].split("</style>", 1)[0]
        state = self.engine.load()
        row = state["rounds"][1]
        current = row["preview_html"]
        head, body = current.split("<style>", 1)
        row["preview_html"] = head + "<style>" + style + "</style>" + body.split("</style>", 1)[1]
        self.assertNotEqual(row["preview_html"], current)
        self.engine.save(state)

    def test_identical_tree_handoff_preserves_review_with_the_v034_preview_wrapper(self) -> None:
        self.independent_visual_rounds([
            "python3", "-c", "from pathlib import Path; print(Path('page.html').read_text().splitlines()[-1])",
        ])
        self.engine.review(1, "Keep the original page title.")
        self.store_v034_preview()
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "Keep the same page")
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        rounds = child.load()["rounds"]
        self.assertEqual([(row["check"], row["status"]) for row in rounds], [("footer", "reviewed")])

    def independent_rounds_with_optional_guard(self) -> None:
        config = json.loads(self.config.read_text())
        config["checks"] = [config["checks"][0], {
            "id": "export-policy",
            "on": ["policy"],
            "argv": ["python3", "-c", "from pathlib import Path; print(Path('other.py').read_text(), end='')"],
            "stdout": "VALUE = 2\n",
            "edit_paths": ["other.py"],
        }, {
            "id": "export-preview",
            "on": ["policy"],
            "argv": ["python3", "-c", "print('OK')"],
            "stdout": "OK\n",
            "inconclusive_exit": 77,
        }]
        self.config.write_text(json.dumps(config))
        self.engine = Engine(self.repo.parent / "replay-trial")
        self.engine.initialize(self.repo, self.config, "HEAD")
        self.drain()
        self.engine.signal("export-policy", "policy", "The export policy needs updating.")
        self.drain(lambda *_: {"summary": "Policy", "files": {"other.py": "VALUE = 2\n"}})
        self.assertIn("export-preview", self.engine.load()["rounds"][1]["verified_checks"])

    def test_reject_preserves_independent_rounds_until_proven_checks_can_run(self) -> None:
        self.independent_rounds_with_optional_guard()
        baseline = self.engine.state_path.read_bytes()
        diff = git(self.engine.worktree, "diff", "HEAD")
        check = self.engine.check

        def unavailable(stage):
            def probe(root, item, settings):
                applied = (root / "other.py").read_text() == "VALUE = 2\n"
                if item["id"] == "export-preview" and (stage == "baseline" or applied):
                    if stage == "sandbox":
                        raise SandboxError("could not open verification sandbox")
                    return ProbeResult(77, "UNCONFIRMED preview tool unavailable\n", "")
                return check(root, item, settings)

            return probe

        for stage in ("baseline", "candidate", "sandbox"):
            with (
                self.subTest(stage=stage),
                patch.object(self.engine, "check", side_effect=unavailable(stage)),
                self.assertRaisesRegex(LoopError, "export-preview.*could not be verified"),
            ):
                self.engine.review(1, "Keep the original CSV layout.")
            self.assertEqual(self.engine.state_path.read_bytes(), baseline)
            self.assertEqual(git(self.engine.worktree, "diff", "HEAD"), diff)

        self.engine.review(1, "Keep the original CSV layout.")
        rows = self.engine.load()["rounds"]
        self.assertEqual([row["status"] for row in rows], ["rejected", "pending"])
        self.assertIn("export-preview", rows[1]["verified_checks"])
        self.assertEqual((self.engine.worktree / "other.py").read_text(), "VALUE = 2\n")
        self.assert_original_untouched()

    def test_reject_still_blocks_a_round_after_an_explicit_optional_check_failure(self) -> None:
        self.independent_rounds_with_optional_guard()
        check = self.engine.check

        def probe(root, item, settings):
            if item["id"] == "export-preview" and (root / "other.py").read_text() == "VALUE = 2\n":
                return ProbeResult(1, "FAIL preview contains an incorrect amount\n", "")
            return check(root, item, settings)

        with patch.object(self.engine, "check", side_effect=probe):
            self.engine.review(1, "Keep the original CSV layout.")
        rows = self.engine.load()["rounds"]
        self.assertEqual([row["status"] for row in rows], ["rejected", "blocked"])
        self.assertEqual(rows[1]["replay_failure"]["check"], "export-preview")
        self.assertIn("incorrect amount", rows[1]["replay_failure"]["observed"])
        self.assertEqual(git(self.engine.worktree, "status", "--porcelain"), "")
        self.assert_original_untouched()

    def test_reject_preserves_state_when_a_recorded_check_is_missing(self) -> None:
        self.independent_rounds_with_optional_guard()
        state = self.engine.load()
        state["rounds"][1]["verified_checks"].append("older-preview-check")
        self.engine.save(state)
        diff = git(self.engine.worktree, "diff", "HEAD")
        with self.assertRaisesRegex(LoopError, "restore older-preview-check"):
            self.engine.review(1, "Keep the original CSV layout.")
        self.assertEqual(self.engine.load(), state)
        self.assertEqual(git(self.engine.worktree, "diff", "HEAD"), diff)

    def assert_replay_summary(self, expected: str) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["--state", str(self.engine.directory), "status", "--summary"]), 0)
        self.assertIn("Blocked during replay: 1", output.getvalue())
        self.assertIn(expected, output.getvalue())


class ProjectPathTests(unittest.TestCase):
    def test_replay_declines_conflicting_edits_without_writing_either_file(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "report.txt"
        path.write_text("An unchanged line\nOriginal amount\n")
        pending = [{
            "path": path.name,
            "before": "An unchanged line\nEdited amount\n",
            "after": "An unchanged line\nRevised amount\n",
        }]
        self.assertEqual(replay_changes(root, pending), ([], ["report.txt"]))
        self.assertEqual(path.read_text(), "An unchanged line\nOriginal amount\n")

    def test_reject_git_metadata_and_noncanonical_paths(self) -> None:
        for name in (".git", ".Git", "src/../other", "src//two", "/absolute"):
            with self.subTest(name=name), self.assertRaises(LoopError):
                safe_path(Path.cwd(), name)

    def test_proposed_excerpt_must_match_once(self) -> None:
        source = {"test.py": "a = 1\nb = 1\n"}
        self.assertEqual(
            apply_edits(source, [{"path": "test.py", "old": "b = 1", "new": "b = 2"}]),
            {"test.py": "a = 1\nb = 2\n"},
        )
        with self.assertRaises(LoopError):
            apply_edits(source, [{"path": "test.py", "old": "1", "new": "2"}])
