from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from sysconfig import get_path
from typing import Any

from .agent import SUPPORTED_HOSTS, Proposer, host_proposer
from .check_evidence import CheckEvidence, evidence_line, readable
from .delivery import check_signal_repo, export_reviewed, poll_github, publish_reviewed, queue_issue
from .engine import ACTIVE_FOCI, TRIAL_FOCI, BusyError, Engine, Round, State, now
from .inspection import default_state, inspect_project, inspection_text, project_states_directory
from .local_budget import LocalAdmissionError, LocalBudgetError
from .preview import PREVIEW_LANGUAGES
from .project import LoopError, committed_target_entry, project_target
from .pytest_runtime import ready_pytest_runtime
from .release import release_reviewed
from .sandbox import SandboxError, require_trial_platform
from .trial_location import bound_trial, register_trial_worktree
from .updates import (
    DAILY_CHECK_MESSAGE,
    STOP_REQUEST,
    active_trial,
    daily_check_recorded,
    observe_revision,
    ready_source_revision,
    refresh_trial,
    request_stop,
    schedule_origin_day,
    trial_chain,
)


def _pytest_summary(state: State) -> None:
    if results := state.get("pytest_baseline"):
        totals = {
            key: sum(r["outcome"] == key for r in results.values())
            for key in ("pass", "fail", "unknown")
        }
        print(
            f"Pytest files at {state['base'][:12]}: {totals['pass']} passed, "
            f"{totals['fail']} failed, {totals['unknown']} unconfirmed."
        )


def parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="beaverloop", description="Run verified local improvement rounds."
    )
    cli.add_argument("--version", action="version", version="%(prog)s " + version("beaverloop"))
    cli.add_argument(
        "--state", type=Path, help="Trial directory (default: a private directory per project)."
    )
    commands = cli.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser(
        "inspect", help="Read a commit, its entry points and its architecture."
    )
    inspect.add_argument(
        "repo", type=Path, nargs="?", default=Path(),
        help="A checkout directory or a committed entry file.",
    )
    inspect.add_argument("--revision", default="HEAD")
    inspect.add_argument(
        "--json", action="store_true", help="Print the complete machine-readable evidence."
    )
    verify = commands.add_parser(
        "verify-templates",
        help="Check declared WeChat template states at one commit without a trial.",
    )
    verify.add_argument("repo", type=Path, nargs="?", default=Path())
    verify.add_argument("--revision", default="HEAD")
    verify.add_argument("--config", type=Path, required=True)
    initialize = commands.add_parser("init", help="Create a trial from a committed Git version.")
    initialize.add_argument("repo", type=Path, help="A checkout directory or a committed entry file.")
    initialize.add_argument(
        "--config", type=Path, help="Override automatic discovery with frozen project checks."
    )
    initialize.add_argument("--revision", default="HEAD")
    initialize.add_argument("--goal", help="Set the business goal before the first round.")
    initialize.add_argument(
        "--host", choices=SUPPORTED_HOSTS, help="Choose the installed proposal host."
    )
    initialize.add_argument("--focus", choices=TRIAL_FOCI, default="repairs")
    for command, help_text in {
        "start": "Start a detached controller.",
        "stop": "Stop after the current attempt.",
        "watch": "Run the controller in the foreground.",
        "run": "Follow committed source when enabled, drain runnable signals, and exit.",
        "resume": "Release a reviewed regression pause.",
        "status": "Show activity, budget and rounds.",
    }.items():
        command_parser = commands.add_parser(command, help=help_text)
        if command == "start":
            command_parser.add_argument(
                "repo", nargs="?", type=Path, help="A checkout directory or a committed entry file."
            )
            command_parser.add_argument("--goal", help="Set the business goal for a new project trial.")
            command_parser.add_argument(
                "--host", choices=SUPPORTED_HOSTS, help="Choose the host for a new project trial."
            )
            command_parser.add_argument(
                "--focus",
                choices=TRIAL_FOCI,
                help="Choose a focus for a new project trial.",
            )
        if command == "status":
            command_parser.add_argument(
                "--summary",
                action="store_true",
                help="Show the current activity and review queue in plain text.",
            )
            command_parser.add_argument("--hook-readiness", action="store_true", help=argparse.SUPPRESS)
        if command in {"start", "watch"}:
            command_parser.add_argument(
                "--github", help="Read labeled issues and failed CI for this origin."
            )
        if command == "watch":
            command_parser.add_argument(
                "--preserve-stop", action="store_true", help=argparse.SUPPRESS
            )
            command_parser.add_argument("--start-installation", help=argparse.SUPPRESS)
    send = commands.add_parser("signal", help="Queue a new event from a project or test runner.")
    send.add_argument("id")
    send.add_argument("kind")
    send.add_argument("message")
    configure = commands.add_parser(
        "configure", help="Adjust the trial goal, investigation focus, proposal host, model or limits, or add a check."
    )
    configure.add_argument("--goal")
    configure.add_argument("--model", help="Choose the model for the next proposal in this trial.")
    configure.add_argument("--host", choices=SUPPORTED_HOSTS, help="Choose the next proposal host.")
    configure.add_argument("--daily-calls", type=int)
    configure.add_argument("--max-pending", type=int)
    configure.add_argument("--focus", choices=ACTIVE_FOCI)
    verification = configure.add_mutually_exclusive_group()
    verification.add_argument("--add-check", type=Path, help="Append one frozen check from JSON.")
    verification.add_argument(
        "--initial-config", type=Path,
        help="Freeze the first checks and edit scope of a whole-project inspection-only trial.",
    )
    refresh = commands.add_parser(
        "refresh", help="Create a successor trial at another committed revision."
    )
    refresh.add_argument("destination", type=Path)
    refresh.add_argument("--revision", default="HEAD")
    export = commands.add_parser(
        "export", help="Reverify reviewed rounds and create local commits in a new copy."
    )
    export.add_argument("destination", type=Path)
    issue = commands.add_parser(
        "issue", help="Read one issue into the trial without posting a response."
    )
    issue.add_argument("repo")
    issue.add_argument("number", type=int)
    publish = commands.add_parser(
        "publish-pr", help="Push reviewed rounds and open a PR in your named fork."
    )
    publish.add_argument("repo")
    publish.add_argument("destination", type=Path)
    release = commands.add_parser(
        "release", help="Authorize merge and GitHub release on the named fork."
    )
    release.add_argument("repo")
    release.add_argument("number", type=int)
    release.add_argument("tag")
    release.add_argument("--head", required=True, help="Reviewed full Git commit ID.")
    review = commands.add_parser(
        "review", help="Print one round's saved changes and verification evidence as JSON."
    )
    review.add_argument("round", type=int)
    preview = commands.add_parser(
        "preview", help="Save the before/after comparison for a visual round."
    )
    preview.add_argument("round", type=int)
    preview.add_argument(
        "--language", choices=PREVIEW_LANGUAGES, default="en",
        help="Language of the review controls (default: English).",
    )
    accept = commands.add_parser("accept", help="Mark a round reviewed, leaving its changes local.")
    accept.add_argument("round", type=int)
    accept.add_argument("--reason", help="Save a design decision for later rounds in this area.")
    reject = commands.add_parser(
        "reject", help="Remove a round and re-verify later independent rounds."
    )
    reject.add_argument("round", type=int)
    reject.add_argument("--reason", required=True)
    return cli


def _selected_proposer(engine: Engine) -> Proposer:
    settings = engine.load()["settings"]
    return host_proposer(settings.get("host", "codex"), settings.get("model"))


def _review_round(engine: Engine, args: argparse.Namespace) -> None:
    if args.reason is not None and not args.reason.strip():
        action = "rejecting" if args.command == "reject" else "accepting"
        raise LoopError(f"Give a reason for {action} the round.")
    if args.command == "reject":
        engine.review(args.round, args.reason)
    else:
        engine.review(args.round, None, accept_reason=args.reason)
    print(engine.load()["activity"])


def _queue_daily_check(engine: Engine) -> None:
    day = now()[:10]
    state = engine.load()
    if state.get("inspection_only"):
        return
    first = schedule_origin_day(engine, state)
    if first and first < day and not daily_check_recorded(engine, state, day, pending=True):
        engine.signal(f"_scheduled-{day}", "scheduled", DAILY_CHECK_MESSAGE, automatic=True)


def _run_pending(engine: Engine) -> None:
    if engine.running():
        raise BusyError("Stop the background controller before using run.")
    if engine.load().get("follow_head"):
        successor = observe_revision(engine)
        if successor:
            engine = successor
            if engine.running():
                raise BusyError("Stop the background controller before using run.")
    with engine.controller():
        while engine.step(_selected_proposer(engine)):
            pass


def _remember_started_installation(
    engine: Engine, installation: str | None, *, replace: bool = False,
) -> None:
    if not installation or not re.fullmatch(r"[0-9a-f]{64}", installation):
        return
    with engine.controller():
        state = engine.load()
        recorded = state.get("controller_installation")
        if state.get("successor") or recorded == installation or (recorded and not replace):
            return
        if not Path.cwd().resolve().is_relative_to(Path(state["repo"]).resolve()):
            return
        state["controller_installation"] = installation
        engine.save(state)


def _wait_for_watch_resources(engine: Engine, error: Exception) -> None:
    if not isinstance(error, BusyError):
        with engine.controller():
            engine.defer_local_work(error)


def watch(
    engine: Engine,
    stop: Path,
    *,
    preserve_stop: bool = False,
    github: str | None = None,
    installation: str | None = None,
    replace_installation: bool = False,
) -> None:
    state = engine.load()
    if github:
        check_signal_repo(engine, github)
    next_github_read = 0.0
    next_local_check = 0.0
    local_stop = stop
    with ExitStack() as locks:
        locks.enter_context(engine.controller("watcher"))
        if not preserve_stop:
            stop.unlink(missing_ok=True)
        while not stop.exists() and not local_stop.exists():
            try:
                _remember_started_installation(engine, installation, replace=replace_installation)
                installation = None
                if time.monotonic() >= next_local_check:
                    next_local_check = time.monotonic() + 10
                    if state.get("follow_head"):
                        successor = observe_revision(engine)
                        if successor:
                            if successor.running():
                                return
                            # Keep ownership of the current trial if acquiring the next one fails.
                            with ExitStack() as incoming:
                                incoming.enter_context(successor.controller("watcher"))
                                locks.close()
                                locks.callback(incoming.pop_all().close)
                            engine = successor
                            state = engine.load()
                            local_stop = engine.directory / STOP_REQUEST
                            next_github_read = 0.0
                            continue
                    _queue_daily_check(engine)
                if github and time.monotonic() >= next_github_read:
                    next_github_read = time.monotonic() + 300
                    try:
                        poll_github(engine, github)
                    except LoopError as error:
                        print(
                            f"GitHub signals unavailable, will retry: {error}",
                            file=sys.stderr,
                            flush=True,
                        )
                with engine.controller():
                    if engine.step(_selected_proposer(engine)):
                        continue
            except (BusyError, LocalAdmissionError, LocalBudgetError) as error:
                _wait_for_watch_resources(engine, error)
            except (LoopError, SandboxError, OSError, ValueError) as error:
                with engine.controller():
                    engine.activity(engine.load(), f"Controller stopped: {error}")
                raise
            time.sleep(1)


def start(engine: Engine, stop: Path, github: str | None = None) -> None:
    if github:
        check_signal_repo(engine, github)
    if engine.running():
        raise LoopError("A background controller is already running.")
    stop.unlink(missing_ok=True)
    with (engine.directory / "watch.log").open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "self_improve",
                "--state",
                str(engine.directory),
                "watch",
                "--preserve-stop",
                "--start-installation",
                _controller_installation() or "",
                *(["--github", github] if github else []),
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        if _await_watcher(engine, process):
            print(f"Controller started (PID {process.pid}).")
            return
    raise LoopError(f"Controller did not start. See {engine.directory / 'watch.log'}.")


def _await_watcher(engine: Engine, process: subprocess.Popen[bytes]) -> bool:
    for _ in range(30):
        # The old lock stays held until the successor is published and locked.
        if engine.running() or active_trial(engine).running():
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.1)
    return False


def _controller_installation() -> str | None:
    launcher = Path(sys.argv[0])
    if launcher.name != "beaverloop":
        launcher = Path(get_path("scripts")) / "beaverloop"
    if not launcher.is_file():
        return None
    return hashlib.sha256(os.fsencode(launcher.resolve())).hexdigest()


def _watch_installation(start_installation: str | None) -> str | None:
    if start_installation is not None:
        return start_installation
    return _controller_installation()


def _print_initial_trial(engine: Engine) -> None:
    state = engine.load()
    if reason := state.get("inspection_only"):
        print(f"Inspection-only trial: {engine.worktree}\n{reason}")
        if state.get("selected_entry"):
            print(
                "Starting the controller retries discovery for the selected file. "
                "If it still needs a check, use 'beaverloop configure --add-check <file>'. "
                "Match the check's signal kinds to the queued work and keep the same --state for a named trial."
            )
        else:
            print(
                "To continue this trial, use 'beaverloop configure --initial-config <file>' "
                "with its first checks and allowed paths. "
                "Keep the same --state for a named trial."
            )
    else:
        print(f"Trial ready: {engine.worktree}")


def _handle_project_command(engine: Engine, args: argparse.Namespace) -> None:
    if args.command == "refresh":
        print(refresh_trial(engine, args.destination, args.revision).directory)
    elif args.command == "init":
        engine.initialize(
            args.repo,
            args.config,
            args.revision,
            focus=args.focus,
            host=args.host,
            goal=args.goal,
            controller_installation=_controller_installation(),
        )
        _print_initial_trial(engine)
    elif args.command == "review":
        print(json.dumps(engine.review_evidence(args.round), indent=2, ensure_ascii=False))
    elif args.command == "export":
        print(export_reviewed(engine, args.destination))
    elif args.command == "issue":
        print(
            "Issue queued."
            if queue_issue(engine, args.repo, args.number)
            else "Issue already recorded."
        )
    elif args.command == "publish-pr":
        print(publish_reviewed(engine, args.destination, args.repo))
    else:
        print(release_reviewed(engine, args.repo, args.number, args.tag, args.head))


def _configure_trial(engine: Engine, args: argparse.Namespace) -> None:
    settings = (args.goal, args.daily_calls, args.max_pending, args.host, args.model)
    adjust_settings = any(value is not None for value in settings)
    if args.add_check is not None:
        if adjust_settings or args.focus is not None:
            raise LoopError("Use --add-check separately from other trial changes.")
        engine.add_check(args.add_check)
    elif args.initial_config is not None:
        if adjust_settings or args.focus is not None:
            raise LoopError("Use --initial-config separately from other trial changes.")
        engine.configure_initial_checks(args.initial_config)
    else:
        engine.configure(
            args.goal, args.daily_calls, args.max_pending, model=args.model, host=args.host,
            focus=args.focus,
        )
    print(engine.load()["activity"])


def print_pending_rounds(rounds: list[dict[str, Any]]) -> None:
    pending = [row for row in rounds if row["status"] == "pending"]
    print(f"Rounds to review: {len(pending)}")
    for row in pending:
        print(f"  {row['number']}. {readable(row['summary'])} ({', '.join(row['paths'])})")
        print(f"     Before: {readable(row['before'])}")
        if row.get("verification"):
            print(f"     Verified after change: {', '.join(row['verification'])}")


def unconfirmed_summary(status: dict[str, Any]) -> str:
    evidence: dict[str, CheckEvidence] = status["check_evidence"]
    unscoped = sum(item.get("source") == "legacy" for item in evidence.values())
    qualifier = f" ({unscoped} with unknown revision)" if unscoped else ""
    return f"Unconfirmed checks: {len(status['inconclusive_checks'])}{qualifier}."


def _print_status_summary(engine: Engine) -> None:
    state = engine.load()
    status: dict[str, Any] = engine.status(state=state)
    print(
        f"Background controller: {'running' if status['background_running'] else 'stopped'}.\n"
        f"{status['activity']}\nTrial state: {status['state_directory']}\n"
        f"Worktree: {status['worktree']}\nPending signals: {status['pending_signals']}. "
        f"{unconfirmed_summary(status)} "
        f"Model calls today: {status['agent_calls_today']}/{status['budget_limit']}.\n"
        f"Goal: {readable(state['settings'].get('goal', 'unspecified'))}\n"
        f"Next proposal model: {status['model'] or 'host default'} ({status['host']})."
    )
    _pytest_summary(state)
    if stale := status["pytest_runtime_pending"]:
        print("Checks awaiting revalidation with installed pytest: " + ", ".join(stale) + ".")
    if entry := status["selected_entry"]:
        print(f"Selected entry: {readable(entry)}")
    if coverage := status["repository_scan_coverage"]:
        print(
            f"Repository scan {coverage['source_revision'][:12]}: "
            f"{coverage['python_scanned']}/{coverage['python_entries']} Python files scanned, "
            f"{coverage['python_gaps']} unconfirmed, "
            f"{coverage['other_entries']} entries outside Python scanning."
        )
    _print_trial_revision(status["base"], status["revision_notice"])
    for note in filter(None, (status["inspection_only"], status["structure_note"])):
        if note not in status["activity"]:
            print(note)
    _print_check_evidence(status)
    print_pending_rounds(status["rounds"])
    _print_blocked_replays(status["rounds"])


def _show_status(engine: Engine, args: argparse.Namespace) -> None:
    if args.hook_readiness:
        try:
            revision = ready_source_revision(engine)
            signals = engine.ready_signals(_selected_proposer(engine))
            runtime = ready_pytest_runtime(engine)
            if revision or signals or runtime:
                require_trial_platform("run")
        except (LoopError, SandboxError, OSError):
            revision, signals, runtime = None, False, False
        print(json.dumps({
            "ready_revision": revision,
            "active_state": str(engine.directory),
            "ready_signals": signals,
            "ready_pytest_runtime": runtime,
        }))
    elif args.summary:
        _print_status_summary(engine)
    else:
        print(json.dumps(engine.status(), indent=2, ensure_ascii=False))


def _print_trial_revision(base: str, notice: dict[str, str]) -> None:
    print(f"Trial revision: {base[:12]}")
    if (revision := notice.get("sha")) and revision != base:
        print(f"Source revision {revision[:12]} is waiting. {readable(notice['reason'])}")
    if checks := notice.get("changed_or_unconfirmed_checks"):
        print(f"Recheck prior evidence for {checks} on this revision.")
    if changed := notice.get("changed_verifiers"):
        print(f"Verification changed on this revision: {changed}. Current results use this version's checks.")
    if count := notice.get("replayed_reviewed_rounds"):
        print(f"Rechecked reviewed rounds in this worktree: {count}.")
    if failure := notice.get("reviewed_replay_failure"):
        print(f"Reviewed edits remain in their previous worktree. {readable(failure)}")


def _print_blocked_replays(rounds: list[Round]) -> None:
    blocked = [row for row in rounds if row["status"] == "blocked"]
    if not blocked:
        return
    print(f"Blocked during replay: {len(blocked)}")
    for row in blocked:
        failure = row.get("replay_failure")
        if failure is None:
            detail = "No replay details were recorded."
        elif failure["reason"] == "source-changed":
            detail = f"Source changed: {', '.join(failure['paths'])}"
        elif failure["reason"] == "check-failed":
            detail = f"Check failed: {failure['check']}"
        else:
            detail = f"Checks unavailable: {', '.join(failure['checks'])}"
        print(f"  {row['number']}. {detail}")


def _print_check_evidence(status: dict[str, Any]) -> None:
    if status["worktree_write_pending"]:
        print("The worktree update is pending. These results belong to the recorded snapshots.")
    if status["last_processed_signal"]:
        print(f"Last processed signal: {status['last_processed_signal']}")
    for name, item in status["check_evidence"].items():
        print(evidence_line(name, item))


def _start_checkout_matches(chain: list[Engine], source: Path, root: Path) -> bool:
    if root == source or any(trial.worktree == root for trial in chain):
        return True
    directory = bound_trial(root, project_states_directory())
    return directory is not None and active_trial(Engine(directory), recover=False).directory == chain[-1].directory


def _require_start_target(chain: list[Engine], state: State, target: Path | None) -> None:
    if target is None:
        return
    root, path = project_target(target)
    if not _start_checkout_matches(chain, Path(state["repo"]), root):
        raise LoopError("This trial belongs to a different checkout. Pick a different --state directory.")
    if path.relative_to(root).as_posix() == state.get("selected_entry"):
        return
    if not path.is_dir() or committed_target_entry(root, "HEAD", path) is not None:
        raise LoopError(
            "This trial uses a different entry. Pass --state with a new directory to start this entry."
        )


def _check_start_settings(state: State, args: argparse.Namespace) -> None:
    if args.host and state["settings"].get("host", "codex") != args.host:
        raise LoopError(
            f"This trial uses another host. Select it with 'beaverloop configure --host {args.host}'."
        )
    if args.focus and state.get("focus", "repairs") != args.focus:
        raise LoopError(
            "This trial already has a different focus. Use "
            f"'beaverloop --state <new-directory> init . --focus {args.focus}' to keep both trials."
        )
    if args.goal is not None and args.goal != state["settings"].get("goal"):
        raise LoopError(
            "This trial already has a goal. Use 'beaverloop configure --goal <goal>' to change it."
        )


def _read_project(args: argparse.Namespace) -> int:
    if args.command == "verify-templates":
        from .template_verification import verify_templates

        code, result = verify_templates(args.repo, args.revision, args.config)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return code
    report = inspect_project(args.repo, args.revision)
    print(
        json.dumps(report, indent=2, ensure_ascii=False) if args.json else inspection_text(report)
    )
    return 0


def _open_start_trial(args: argparse.Namespace) -> Engine:
    target = args.repo or Path.cwd()
    engine = Engine(args.state or default_state(target, reenter=True))
    if engine.directory.exists() or (args.repo is None and args.state is not None):
        return engine
    engine.initialize(
        target,
        None,
        "HEAD",
        focus=args.focus or "repairs",
        host=args.host,
        goal=args.goal,
        controller_installation=_controller_installation(),
    )
    return engine


def _register_started_worktrees(chain: list[Engine], source: Path) -> None:
    for archived in chain[:-1]:
        if archived.worktree.is_dir():
            register_trial_worktree(archived.worktree, source)
    register_trial_worktree(chain[-1].worktree, source)


def _handle_start(args: argparse.Namespace) -> None:
    chain = trial_chain(_open_start_trial(args))
    engine = chain[-1]
    state = engine.load()
    _require_start_target(chain, state, args.repo)
    _check_start_settings(state, args)
    if args.state is not None:
        _register_started_worktrees(chain, Path(state["repo"]))
    if state.get("inspection_only"):
        _print_initial_trial(engine)
    if (args.state is None or args.repo is not None) and engine.running() and not args.github:
        print(f"Controller already running for {engine.worktree}.")
    else:
        start(engine, engine.directory / STOP_REQUEST, args.github)
    if args.state is None:
        print(f"Use 'beaverloop status --summary' from {readable(state['repo'])} to see progress.")


def _command_scope(engine: Engine, args: argparse.Namespace) -> Engine:
    # Explicit state pins round operations. Controller commands follow the active trial.
    if args.command == "status":
        return active_trial(engine, recover=not args.hook_readiness)
    if args.command in {"configure", "stop", "run", "resume", "watch"} or (
        args.state is None and args.command not in {"init", "signal"}
    ):
        return active_trial(engine)
    return engine


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command in {"inspect", "verify-templates"}:
            return _read_project(args)
        require_trial_platform(args.command)
        if args.command == "start":
            _handle_start(args)
            return 0
        directory = args.state or (
            default_state(args.repo, args.revision)
            if args.command == "init"
            else default_state(Path.cwd(), reenter=True)
        )
        engine = Engine(directory)
        engine = _command_scope(engine, args)
        stop = engine.directory / STOP_REQUEST
        if args.command == "configure":
            _configure_trial(engine, args)
        elif args.command in {"refresh", "init", "review", "export", "issue", "publish-pr", "release"}:
            _handle_project_command(engine, args)
        elif args.command == "preview":
            print(engine.preview(args.round, language=args.language))
        elif args.command == "status":
            _show_status(engine, args)
        elif args.command == "signal":
            queued = engine.signal(args.id, args.kind, args.message)
            print("Signal queued." if queued else "Signal already recorded.")
        elif args.command == "resume":
            engine.resume()
            print(engine.load()["activity"])
        elif args.command == "stop":
            request_stop(engine)
            print("Stop requested. The current attempt may finish.")
        elif args.command == "watch":
            watch(
                engine,
                stop,
                preserve_stop=args.preserve_stop,
                github=args.github,
                installation=_watch_installation(args.start_installation),
                replace_installation=args.start_installation is not None,
            )
        elif args.command == "run":
            _run_pending(engine)
        else:
            _review_round(engine, args)
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    except (LoopError, SandboxError, LocalAdmissionError, LocalBudgetError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"beaverloop: {error}", file=sys.stderr)
        return 1
    return 0
