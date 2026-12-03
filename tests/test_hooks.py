import hashlib
import io
import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from self_improve.cli import main
from self_improve.engine import Engine
from self_improve.project import git
from self_improve.sandbox import SandboxError
from self_improve.updates import observe_revision

ROOT = Path(__file__).resolve().parents[1]
handle = runpy.run_path(str(ROOT / "hooks" / "trial.py"))["handle"]


class HookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        (self.repo / "app.py").write_text("ok\n")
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
            "fixture",
        )
        self.engine = Engine(self.root / "trial with space")
        self.engine.initialize(self.repo, ROOT / "examples/report/config.json", "HEAD")
        self.data = self.root / "plugin data"
        environment = patch.dict(os.environ, PLUGIN_DATA=str(self.data))
        environment.start()
        self.addCleanup(environment.stop)

    def event(self, name, cwd=None, session_id="trial-session", **extra):
        return handle(
            {
                "hook_event_name": name,
                "session_id": session_id,
                "cwd": str(cwd or self.engine.worktree),
                **extra,
            }
        )

    def start(self):
        return self.event("SessionStart")["hookSpecificOutput"]["additionalContext"]

    def installed_controller(self):
        path = self.root / "bin" / "beaverloop"
        path.parent.mkdir()
        path.write_text(
            f"#!{sys.executable}\n"
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
            "from self_improve.cli import main\n"
            "raise SystemExit(main())\n"
        )
        path.chmod(0o755)
        state = self.engine.load()
        state["controller_installation"] = hashlib.sha256(os.fsencode(path)).hexdigest()
        self.engine.save(state)
        return path

    def advance_source(self):
        git(self.repo, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "new source")
        return git(self.repo, "rev-parse", "HEAD").strip()

    def test_start_returns_feedback_and_queue_from_a_nested_worktree_directory(self):
        folder = self.engine.worktree / "nested"
        folder.mkdir()
        state = self.engine.load()
        state["feedback"] = ["keep existing wording"]
        state["rounds"] = [
            {"status": "pending", "number": 1, "check": "normal", "summary": "repair heading"}
        ]
        self.engine.save(state)
        text = self.event("SessionStart", cwd=folder)["hookSpecificOutput"]["additionalContext"]
        summary = json.loads(text.splitlines()[-1])
        self.assertEqual(summary["review_feedback"], ["keep existing wording"])
        self.assertEqual(summary["pending_rounds"][0]["summary"], "repair heading")
        self.assertEqual(summary["queued_signals"], 1)
        self.assertEqual(
            self.event("SessionStart", cwd=self.engine.directory)["hookSpecificOutput"][
                "hookEventName"
            ],
            "SessionStart",
        )

    def test_unbound_checkout_has_no_hook_output_or_files(self):
        self.assertEqual(self.event("SessionStart", cwd=self.repo), {})
        self.assertEqual(
            self.event("PreToolUse", cwd=self.engine.worktree, tool_name="apply_patch"), {}
        )
        self.assertEqual(self.event("Stop", cwd=self.repo, stop_hook_active=False), {})
        self.assertFalse(self.data.exists())

    def test_direct_edits_and_arbitrary_commands_block_even_when_the_tool_changes_workdir(self):
        self.start()
        target = self.engine.directory / "state.json"
        for name, args in [
            ("apply_patch", {"command": str(target)}),
            ("Bash", {"command": "git checkout main"}),
            ("Bash", {"command": "python3"}),
            ("mcp__fs__write", {"path": str(target)}),
            ("Bash", {"command": f"beaverloop --state {self.repo} status"}),
            ("Bash", {"command": f"beaverloop --state {self.engine.directory} status --unused"}),
            ("Bash", {"command": "git diff ; echo extra"}),
        ]:
            with self.subTest(name=name, args=args):
                decision = self.event("PreToolUse", cwd=self.repo, tool_name=name, tool_input=args)
                self.assertEqual(decision["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertEqual(
            self.event("PreToolUse", session_id="other", cwd=self.repo, tool_name="Bash"), {}
        )

    def test_supported_commands_are_rebuilt_with_literal_arguments_and_scoped_paths(self):
        legacy = self.engine.load()
        legacy.pop("controller_installation", None)
        self.engine.save(legacy)
        self.start()
        prefix = ["beaverloop", "--state", str(self.engine.directory)]

        def rewritten(command):
            result = self.event(
                "PreToolUse", cwd=self.repo, tool_name="Bash", tool_input={"command": command}
            )
            out = result["hookSpecificOutput"]
            self.assertEqual(out["permissionDecision"], "allow")
            return out["updatedInput"]["command"]

        runner = "/opt/beaverloop/bin/beaverloop"
        with patch("shutil.which", return_value=runner):
            for rest in (
                ["status"],
                ["status", "--summary"],
                ["run"],
                ["resume"],
                ["signal", "event", "feedback", "hello"],
                ["accept", "1"],
                ["review", "1"],
                ["accept", "1", "--reason", "preserve `summary`; ok"],
                ["reject", "2", "--reason", "keep `old` wording; ok"],
            ):
                self.assertEqual(
                    rewritten(shlex.join(prefix + rest)), shlex.join([runner, *prefix[1:], *rest])
                )
        diff = shlex.split(rewritten("git diff"))
        self.assertIn(str(self.engine.worktree), diff)
        self.assertIn(self.engine.load()["base"], diff)
        self.assertIn("--no-ext-diff", diff)

    def test_missing_launcher_leaves_pending_work_for_the_original_checkout(self):
        prefix = ["beaverloop", "--state", str(self.engine.directory)]
        before = self.engine.load()
        with patch("shutil.which", return_value=None):
            context = self.start()
            self.assertEqual(self.event("Stop", stop_hook_active=False), {})
            summary = json.loads(context.splitlines()[-1])
            self.assertFalse(summary["controller_available"])
            self.assertIn("原项目", context)
            self.assertIn(shlex.join(prefix[1:]), context)
            self.assertEqual(summary["queued_signals"], 1)
            result = self.event(
                "PreToolUse",
                tool_name="Bash",
                tool_input={"command": shlex.join(prefix + ["run"])},
            )["hookSpecificOutput"]
            self.assertEqual(result["permissionDecision"], "deny")
            self.assertIn("原项目", result["permissionDecisionReason"])
        self.assertEqual(self.engine.load(), before)
        with (
            patch("shutil.which", return_value="/opt/beaverloop/bin/beaverloop"),
            patch.dict(handle.__globals__, _controller_trial_info=lambda path, _: {"active_state": str(path)}),
        ):
            self.assertEqual(self.event("Stop", stop_hook_active=False)["decision"], "block")
            self.assertTrue(json.loads(self.start().splitlines()[-1])["controller_available"])

    def test_resuming_uses_the_recorded_installation_from_available_commands(self):
        old = self.root / "older" / "beaverloop"
        selected = self.root / "selected" / "beaverloop"
        for executable in (old, selected):
            executable.parent.mkdir()
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        state = self.engine.load()
        state["controller_installation"] = hashlib.sha256(os.fsencode(selected)).hexdigest()
        self.engine.save(state)
        command = shlex.join(["beaverloop", "--state", str(self.engine.directory), "run"])
        alias = self.root / "linked" / "beaverloop"
        alias.parent.mkdir()
        alias.symlink_to(selected)

        with patch.dict(os.environ, PATH=os.pathsep.join(map(str, (old.parent, alias.parent)))):
            summary = json.loads(self.start().splitlines()[-1])
            self.assertTrue(summary["controller_available"])
            result = self.event(
                "PreToolUse", tool_name="Bash", tool_input={"command": command}
            )["hookSpecificOutput"]
            actual = shlex.split(result["updatedInput"]["command"])
            self.assertEqual(actual, [str(selected), "--state", str(self.engine.directory), "run"])

        with patch.dict(os.environ, PATH=str(old.parent)):
            self.assertFalse(json.loads(self.start().splitlines()[-1])["controller_available"])
            self.assertEqual(self.event("Stop", stop_hook_active=False), {})
            result = self.event(
                "PreToolUse", tool_name="Bash", tool_input={"command": command}
            )["hookSpecificOutput"]
            self.assertEqual(result["permissionDecision"], "deny")
        self.assertEqual(self.engine.load(), state)

    def test_pinned_launcher_is_found_in_uv_locations_outside_path(self):
        pinned = self.installed_controller()
        stale = self.root / "path" / "beaverloop"
        stale.parent.mkdir()
        stale.write_text("#!/bin/sh\nexit 0\n")
        stale.chmod(0o755)
        state = self.engine.load()
        command = shlex.join(["beaverloop", "--state", str(self.engine.directory), "run"])
        user_home = self.root / "isolated-user"
        data = self.root / "xdg" / "share"
        data.mkdir(parents=True)
        environment = {
            "PATH": os.pathsep.join(map(str, (stale.parent, "/usr/bin", "/bin"))),
            "UV_TOOL_BIN_DIR": "",
            "XDG_BIN_HOME": "",
            "XDG_DATA_HOME": "",
        }
        for location, setting in (
            (self.root / "custom bin", {"UV_TOOL_BIN_DIR": str(self.root / "custom bin")}),
            (self.root / "xdg bin", {"XDG_BIN_HOME": str(self.root / "xdg bin")}),
            (data.parent / "bin", {"XDG_DATA_HOME": str(data)}),
            (user_home / ".local" / "bin", {}),
        ):
            with self.subTest(location=location):
                location.mkdir(parents=True)
                alias = location / "beaverloop"
                alias.symlink_to(pinned)
                with patch.dict(os.environ, {**environment, **setting}), patch.object(
                    Path, "home", return_value=user_home
                ):
                    summary = json.loads(self.start().splitlines()[-1])
                    self.assertTrue(summary["controller_available"])
                    self.assertEqual(self.event("Stop", stop_hook_active=False)["decision"], "block")
                    result = self.event(
                        "PreToolUse", tool_name="Bash", tool_input={"command": command}
                    )["hookSpecificOutput"]
                    self.assertEqual(result["permissionDecision"], "allow")
                    self.assertEqual(
                        shlex.split(result["updatedInput"]["command"]),
                        [str(pinned), "--state", str(self.engine.directory), "run"],
                    )
                    alias.unlink()
                    self.assertFalse(json.loads(self.start().splitlines()[-1])["controller_available"])
                    self.assertEqual(self.event("Stop", stop_hook_active=False), {})
        self.assertEqual(self.engine.load(), state)

    def test_archived_session_uses_rebound_installation_and_checks_the_handoff_link(self):
        older = self.installed_controller()
        updated = self.root / "updated" / "beaverloop"
        updated.parent.mkdir()
        shutil.copy2(older, updated)
        with patch.dict(os.environ, PATH=str(older.parent)):
            self.start()
        self.advance_source()
        child = observe_revision(self.engine)
        active = child.load()
        active["controller_installation"] = hashlib.sha256(os.fsencode(updated)).hexdigest()
        child.save(active)
        command = shlex.join(["beaverloop", "--state", str(child.directory), "review", "1"])
        for directories in ((older.parent, updated.parent), (updated.parent,)):
            with patch.dict(os.environ, PATH=os.pathsep.join(map(str, directories))):
                result = self.event("PreToolUse", tool_name="Bash", tool_input={"command": command})
                allowed = result["hookSpecificOutput"]
                self.assertEqual(allowed["permissionDecision"], "allow")
                self.assertEqual(shlex.split(allowed["updatedInput"]["command"])[0], str(updated))
        readiness = Mock(return_value={"active_state": str(child.directory), "ready_signals": True})
        with (
            patch.dict(os.environ, PATH=str(updated.parent)),
            patch.dict(handle.__globals__, _controller_trial_info=readiness),
        ):
            self.assertEqual(self.event("Stop", stop_hook_active=False)["decision"], "block")
            readiness.assert_called_once_with(self.engine.directory, str(updated))
        child.save({**active, "predecessor": str(self.root / "unrelated")})
        with patch.dict(os.environ, PATH=str(updated.parent)), patch("subprocess.run") as run:
            output = self.event("PreToolUse", tool_name="Bash", tool_input={"command": command})
            self.assertEqual(output["hookSpecificOutput"]["permissionDecision"], "deny")
            run.assert_not_called()

    def test_stop_allows_readiness_that_finishes_before_the_hook_deadline(self):
        launcher = self.installed_controller()
        payload = {"active_state": str(self.engine.directory), "ready_signals": True}

        def slow_probe(command, *, timeout, **_kwargs):
            if timeout < 5.2:
                raise subprocess.TimeoutExpired(command, timeout)
            return subprocess.CompletedProcess(command, 0, json.dumps(payload))

        with patch.dict(os.environ, PATH=str(launcher.parent)), patch("subprocess.run", side_effect=slow_probe):
            self.start()
            self.assertEqual(self.event("Stop", stop_hook_active=False).get("decision"), "block")

    def test_unreadable_state_cannot_authorize_a_controller_command(self):
        self.start()
        command = shlex.join(["beaverloop", "--state", str(self.engine.directory), "run"])
        for contents in ("{", "[]", "{}", '{"version": 2}'):
            with self.subTest(contents=contents):
                self.engine.state_path.write_text(contents)
                result = self.event(
                    "PreToolUse", tool_name="Bash", tool_input={"command": command}
                )["hookSpecificOutput"]
                self.assertEqual(result["permissionDecision"], "deny")
                self.assertEqual(self.event("Stop", stop_hook_active=False), {})

    def test_inspection_shows_retained_signals_without_requesting_a_run(self):
        self.engine = Engine(self.root / "inspection")
        self.engine.initialize(self.repo, None, "HEAD")
        self.engine.signal("observed", "feedback", "Keep this observation.")
        with patch("shutil.which", return_value="/opt/beaverloop/bin/beaverloop"):
            for processed in ([], ["startup", "observed"]):
                with self.subTest(processed=processed):
                    state = self.engine.load()
                    state["processed"] = processed
                    self.engine.save(state)
                    summary = json.loads(self.start().splitlines()[-1])
                    self.assertEqual(summary["queued_signals"], 2)
                    self.assertEqual(self.event("Stop", stop_hook_active=False), {})
                    self.assertEqual(self.engine.load(), state)

    def test_stop_continues_only_once_and_only_when_runnable(self):
        self.start()

        def stop(active=False):
            return self.event("Stop", stop_hook_active=active)

        runner = patch("shutil.which", return_value="/opt/beaverloop/bin/beaverloop")
        runner.start()
        self.addCleanup(runner.stop)
        self.enterContext(patch.dict(
            handle.__globals__, _controller_trial_info=lambda path, _: {"active_state": str(path)},
        ))
        self.assertEqual(stop()["decision"], "block")
        self.assertEqual(stop(True), {})
        for role in ("watcher", "controller"):
            with self.engine.controller(role):
                self.assertEqual(stop(), {})
        marker = self.engine.directory / "stop.requested"
        marker.touch()
        self.assertEqual(stop(), {})
        marker.unlink()
        state = self.engine.load()
        for change in (
            {"processed": ["startup"]},
            {"pause_reason": "repeated reversal"},
            {"activity": "Controller stopped: broken check"},
            {"rounds": [{"status": "pending"}] * state["settings"]["max_pending"]},
            {
                "budget_day": datetime.now(UTC).date().isoformat(),
                "calls_today": state["settings"]["max_calls_per_day"],
            },
        ):
            with self.subTest(change=change):
                self.engine.save({**state, **change})
                self.assertEqual(stop(), {})

    def test_stop_uses_verified_readiness_for_a_wait_and_at_the_proposal_limit(self):
        with patch("shutil.which", return_value="/opt/beaverloop/bin/beaverloop"):
            self.start()
            response = {"active_state": str(self.engine.directory), "ready_signals": False}
            with patch.dict(handle.__globals__, _controller_trial_info=lambda *_: response):
                self.assertEqual(self.event("Stop", stop_hook_active=False), {})
                current = self.engine.load()
                current["budget_day"] = datetime.now(UTC).date().isoformat()
                current["calls_today"] = current["settings"]["max_calls_per_day"]
                self.engine.save(current)
                response["ready_signals"] = True
                self.assertEqual(self.event("Stop", stop_hook_active=False)["decision"], "block")
                response["active_state"] = str(self.root / "other-trial")
                self.assertEqual(self.event("Stop", stop_hook_active=False), {})

    def test_idle_bound_session_can_apply_runtime_readiness_without_a_queued_signal(self):
        runner = self.installed_controller()
        state = self.engine.load()
        state["processed"] = ["startup"]
        self.engine.save(state)
        with patch.dict(os.environ, PATH=str(runner.parent)):
            self.start()
            output = {
                "active_state": str(self.engine.directory),
                "ready_signals": False,
                "ready_pytest_runtime": True,
            }
            with patch.dict(handle.__globals__, _controller_trial_info=lambda *_: output):
                notice = self.event("Stop", stop_hook_active=False)
                self.assertEqual(notice.get("decision"), "block")
                self.assertIn("pytest", notice["reason"])
                self.assertIn("原项目的普通终端", notice["reason"])
                self.assertIn(shlex.join([str(runner), "--state", str(self.engine.directory), "run"]), notice["reason"])
                state_before_revision = self.engine.load()
                self.engine.save({**state_before_revision, "follow_head": True})
                output["ready_revision"] = "a" * 40
                with_revision = self.event("Stop", stop_hook_active=False)
                self.assertIn("a" * 12, with_revision["reason"])
                self.engine.save(state_before_revision)
                output["ready_revision"] = None
                self.assertEqual(self.event("Stop", stop_hook_active=True), {})
                marker = self.engine.directory / "stop.requested"
                marker.touch()
                self.assertEqual(self.event("Stop", stop_hook_active=False), {})
                marker.unlink()
                output["ready_pytest_runtime"] = False
                self.assertEqual(self.event("Stop", stop_hook_active=False), {})
        self.assertEqual(self.engine.load(), state)

    def test_command_readiness_is_quiet_when_the_verification_sandbox_cannot_start(self):
        original = self.engine.state_path.read_bytes()

        def platform(command):
            if command == "run":
                raise SandboxError("verification sandbox unavailable")

        stdout = io.StringIO()
        with (
            redirect_stdout(stdout),
            patch("self_improve.cli.require_trial_platform", side_effect=platform) as preflight,
            patch("self_improve.cli.ready_pytest_runtime", return_value=True),
            patch("self_improve.cli.ready_source_revision", return_value="a" * 40),
            patch.object(Engine, "ready_signals", return_value=True),
        ):
            status = main(["--state", str(self.engine.directory), "status", "--hook-readiness"])
        self.assertEqual(status, 0)
        self.assertEqual([entry.args for entry in preflight.call_args_list], [("status",), ("run",)])
        readiness = json.loads(stdout.getvalue())
        self.assertEqual(readiness["active_state"], str(self.engine.directory))
        self.assertFalse(readiness["ready_pytest_runtime"])
        self.assertFalse(readiness["ready_signals"])
        self.assertIsNone(readiness["ready_revision"])
        self.assertEqual(self.engine.state_path.read_bytes(), original)

    def test_idle_bound_session_requests_one_run_for_a_ready_source_revision(self):
        config = self.root / "follow.json"
        config.write_text(json.dumps({
            "goal": "Keep the saved output", "allow": ["app.py"],
            "checks": [{
                "id": "saved-output", "argv": ["cat", "app.py"], "stdout": "ok\n",
                "on": ["startup", "revision"],
            }],
        }))
        self.engine = Engine(self.root / "following")
        self.engine.initialize(self.repo, config, "HEAD")
        runner = self.installed_controller()
        subprocess.run([runner, "--state", self.engine.directory, "run"], check=True)
        with patch("shutil.which", return_value=str(runner)):
            self.start()
            self.assertEqual(self.event("Stop", stop_hook_active=False), {})
            new = self.advance_source()
            before = self.engine.load()
            decision = self.event("Stop", stop_hook_active=False)
            self.assertEqual(decision.get("decision"), "block")
            self.assertIn(new[:12], decision["reason"])
            self.assertEqual(self.engine.load(), before)
            self.assertEqual(self.event("Stop", stop_hook_active=True), {})
            args = ["beaverloop", "--state", str(self.engine.directory), "run"]
            tool = self.event("PreToolUse", tool_name="Bash", tool_input={"command": shlex.join(args)})
            command = shlex.split(tool["hookSpecificOutput"]["updatedInput"]["command"])
            subprocess.run(command, check=True)
            child = Engine(Path(self.engine.load()["successor"]))
            self.assertEqual(child.load()["base"], new)
            self.assertEqual(child.load()["calls_today"], 0)
            self.assertEqual(child.status()["check_evidence"]["saved-output"]["outcome"], "passed")
            self.assertEqual(self.event("Stop", stop_hook_active=False), {})

    def test_idle_hook_waits_for_verified_controller_and_unblocked_following_trial(self):
        runner = self.installed_controller()
        self.advance_source()
        state = {**self.engine.load(), "processed": ["startup"]}
        with patch("shutil.which", return_value=str(runner)):
            self.start()
            for update in (
                {"follow_head": False},
                {"controller_installation": None},
                {"rounds": [{"status": "pending", "number": 1}]},
            ):
                with self.subTest(update=update):
                    self.engine.save({**state, **update})
                    self.assertEqual(self.event("Stop", stop_hook_active=False), {})
                    self.assertEqual(self.engine.load(), {**state, **update})
            self.engine.save(state)
            (self.engine.worktree / "app.py").write_text("manual edit\n")
            self.assertEqual(self.event("Stop", stop_hook_active=False), {})
            self.assertEqual((self.engine.worktree / "app.py").read_text(), "manual edit\n")
            self.assertEqual(self.engine.load(), state)

    def test_bound_session_follows_new_signals_and_commits_after_a_handoff(self):
        config = self.root / "follow-handoffs.json"
        config.write_text(json.dumps({
            "goal": "Keep the saved output", "allow": ["app.py"],
            "checks": [{"id": "saved", "argv": ["cat", "app.py"], "stdout": "ok\n"}],
        }))
        self.engine = Engine(self.root / "following-handoffs")
        self.engine.initialize(self.repo, config, "HEAD")
        runner = self.installed_controller()
        bound = ["beaverloop", "--state", str(self.engine.directory)]

        def stop(**options):
            return self.event("Stop", **{"stop_hook_active": False, **options})

        def execute(*args):
            event = self.event(
                "PreToolUse", tool_name="Bash", tool_input={"command": shlex.join([*bound, *args])},
            )["hookSpecificOutput"]
            command = shlex.split(event["updatedInput"]["command"])
            subprocess.run(command, check=True)

        with patch("shutil.which", return_value=str(runner)):
            self.start()
            execute("run")
            self.advance_source()
            self.assertEqual(stop()["decision"], "block")
            execute("run")
            child = Engine(Path(self.engine.load()["successor"]))
            self.assertEqual(stop(), {})

            execute("signal", "later-feedback", "feedback", "Retain the output.")
            with child.controller("watcher"):
                self.assertEqual(stop(), {})
            self.assertEqual(stop()["decision"], "block")
            self.assertIn(shlex.join(bound), stop()["reason"])
            self.assertEqual(stop(stop_hook_active=True), {})
            summary = json.loads(self.start().splitlines()[-1])
            self.assertTrue(summary["archived_worktree"])
            self.assertEqual(summary["queued_signals"], 1)
            execute("run")
            self.assertEqual(child.status()["check_evidence"]["saved"]["event"], "later-feedback")
            self.assertEqual(stop(), {})

            latest = self.advance_source()
            self.assertIn(latest[:12], stop()["reason"])
            execute("run")
            active = Engine(Path(child.load()["successor"]))
            self.assertEqual(active.load()["base"], latest)
            self.assertEqual(active.status()["check_evidence"]["saved"]["outcome"], "passed")
            execute("stop")
            execute("signal", "held-feedback", "feedback", "Continue after a pause.")
            self.assertEqual(stop(), {})
            self.assertEqual(active.status()["pending_signals"], 1)

    def test_archived_session_can_review_explicit_active_trial_and_no_other_trial(self):
        runner = self.installed_controller()
        self.advance_source()
        child = observe_revision(self.engine)
        self.assertIsNotNone(child)
        unrelated = Engine(self.root / "separate trial")
        unrelated.initialize(self.repo, ROOT / "examples/report/config.json", "HEAD")

        def before_tool(args):
            return self.event(
                "PreToolUse", tool_name="Bash", tool_input={"command": shlex.join(args)}
            )["hookSpecificOutput"]

        with patch("shutil.which", return_value=str(runner)):
            context = self.start()
            prefix = ["beaverloop", "--state", str(child.directory)]
            for rest in (
                ["review", "1"], ["preview", "1"], ["preview", "1", "--language", "zh-CN"],
                ["preview", "1", "--language", "en"],
                ["accept", "1", "--reason", "literal; `text`"], ["reject", "1", "--reason", "reviewed reason"],
            ):
                with self.subTest(rest=rest):
                    result = before_tool(prefix + rest)
                    self.assertEqual(result["permissionDecision"], "allow")
                    self.assertEqual(shlex.split(result["updatedInput"]["command"]),
                                     [str(runner), *prefix[1:], *rest])
            diff = before_tool(["git", "-C", str(child.worktree), "diff"])
            self.assertEqual(diff["permissionDecision"], "allow")
            active = shlex.split(diff["updatedInput"]["command"])
            self.assertIn(str(child.worktree), active)
            self.assertIn(child.load()["base"], active)
            self.assertIn("--no-textconv", active)
            historic = before_tool(["git", "diff"])
            self.assertIn(str(self.engine.worktree), shlex.split(historic["updatedInput"]["command"]))
            for args in (
                ["git", "-C", str(unrelated.worktree), "diff"],
                ["beaverloop", "--state", str(unrelated.directory), "accept", "1"],
                ["beaverloop", "--state", str(unrelated.directory), "preview", "1", "--language", "zh-CN"],
                prefix + ["preview", "1", "--language", "unknown"],
                prefix + ["preview", "1", "--language", "en", "--other"],
                prefix + ["run"],
                ["git", "-C", str(child.worktree), "diff", "--ext-diff"],
            ):
                with self.subTest(args=args):
                    self.assertEqual(before_tool(args)["permissionDecision"], "deny")
            self.assertIn("归档", context)
            staged = child.directory / "handoff-state.json"
            child.state_path.replace(staged)
            self.assertEqual(before_tool(prefix + ["preview", "1"])["permissionDecision"], "deny")
            self.assertTrue(staged.is_file())
            self.assertFalse(child.state_path.exists())
