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

from .agent import host_proposer
from .delivery import check_signal_repo, export_reviewed, poll_github, publish_reviewed, queue_issue
from .engine import BusyError, Engine
from .inspection import default_state, inspect_project, inspection_text
from .project import LoopError
from .release import release_reviewed
from .sandbox import SandboxError
from .updates import active_trial, observe_revision, refresh_trial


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
    inspect.add_argument("repo", type=Path, nargs="?", default=Path("."))
    inspect.add_argument("--revision", default="HEAD")
    inspect.add_argument(
        "--json", action="store_true", help="Print the complete machine-readable evidence."
    )
    initialize = commands.add_parser("init", help="Create a trial from a committed Git version.")
    initialize.add_argument("repo", type=Path)
    initialize.add_argument(
        "--config", type=Path, help="Override automatic discovery with frozen project checks."
    )
    initialize.add_argument("--revision", default="HEAD")
    initialize.add_argument(
        "--host", choices=["codex", "pi"], help="Choose the installed proposal host."
    )
    initialize.add_argument("--focus", choices=["repairs", "structure"], default="repairs")
    for command, help_text in {
        "start": "Start a detached controller.",
        "stop": "Stop after the current attempt.",
        "watch": "Run the controller in the foreground.",
        "run": "Drain runnable signals and exit.",
        "resume": "Release a reviewed regression pause.",
        "status": "Show activity, budget and rounds.",
    }.items():
        command_parser = commands.add_parser(command, help=help_text)
        if command == "start":
            command_parser.add_argument(
                "--host", choices=["codex", "pi"], help="Choose the host for a new project trial."
            )
            command_parser.add_argument(
                "--focus",
                choices=["repairs", "structure"],
                help="Choose a focus for a new project trial.",
            )
        if command == "status":
            command_parser.add_argument(
                "--summary",
                action="store_true",
                help="Show the current activity and review queue in plain text.",
            )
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
    configure = commands.add_parser("configure", help="Adjust the current goal and usage limits.")
    configure.add_argument("--goal")
    configure.add_argument("--daily-calls", type=int)
    configure.add_argument("--max-pending", type=int)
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
    preview = commands.add_parser(
        "preview", help="Save the before/after comparison for a visual round."
    )
    preview.add_argument("round", type=int)
    accept = commands.add_parser("accept", help="Mark a round reviewed, leaving its changes local.")
    accept.add_argument("round", type=int)
    reject = commands.add_parser(
        "reject", help="Remove a round and re-verify later independent rounds."
    )
    reject.add_argument("round", type=int)
    reject.add_argument("--reason", required=True)
    return cli


def _remember_started_installation(engine: Engine, installation: str | None) -> None:
    if not installation or not re.fullmatch(r"[0-9a-f]{64}", installation):
        return
    with engine.controller():
        state = engine.load()
        if state.get("controller_installation") or state.get("successor"):
            return
        if not Path.cwd().resolve().is_relative_to(Path(state["repo"]).resolve()):
            return
        state["controller_installation"] = installation
        engine.save(state)


def watch(
    engine: Engine,
    stop: Path,
    *,
    preserve_stop: bool = False,
    github: str | None = None,
    installation: str | None = None,
) -> None:
    state = engine.load()
    propose = host_proposer(state["settings"].get("host", "codex"), state["settings"]["model"])
    if github:
        check_signal_repo(engine, github)
    next_github_read = 0.0
    next_inspection = 0.0
    local_stop = stop
    with ExitStack() as locks:
        locks.enter_context(engine.controller("watcher"))
        if not preserve_stop:
            stop.unlink(missing_ok=True)
        while not stop.exists() and not local_stop.exists():
            try:
                _remember_started_installation(engine, installation)
                installation = None
                if state.get("follow_head") and time.monotonic() >= next_inspection:
                    next_inspection = time.monotonic() + 10
                    successor = observe_revision(engine)
                    if successor:
                        if successor.running():
                            return
                        locks.enter_context(successor.controller("watcher"))
                        engine = successor
                        state = engine.load()
                        local_stop = engine.directory / "stop.requested"
                        continue
                    from .engine import now
                    from .project import read_json

                    day = now()[:10]
                    first = read_json(engine.inbox / "startup.json")["created"][:10]
                    if day != first:
                        event_id = f"scheduled-{day}"
                        if not (engine.inbox / f"{event_id}.json").exists():
                            engine.signal(
                                event_id, "scheduled", "Recheck the project's daily offline checks."
                            )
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
                    if engine.step(propose):
                        continue
            except BusyError:
                pass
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
        for _ in range(30):
            if engine.running():
                print(f"Controller started (PID {process.pid}).")
                return
            if process.poll() is not None:
                break
            time.sleep(0.1)
    raise LoopError(f"Controller did not start. See {engine.directory / 'watch.log'}.")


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
            controller_installation=_controller_installation(),
        )
        print(f"Trial ready: {engine.worktree}")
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


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "inspect":
            report = inspect_project(args.repo, args.revision)
            print(
                json.dumps(report, indent=2, ensure_ascii=False)
                if args.json
                else inspection_text(report)
            )
            return 0
        if sys.platform != "darwin":
            raise LoopError(
                "Local improvement trials require macOS. Use 'beaverloop inspect' for read-only diagnosis."
            )
        directory = args.state or default_state(args.repo if args.command == "init" else Path.cwd())
        engine = Engine(directory)
        if args.state is None and args.command == "start" and not engine.directory.exists():
            engine.initialize(
                Path.cwd(),
                None,
                "HEAD",
                focus=args.focus or "repairs",
                host=args.host,
                controller_installation=_controller_installation(),
            )
        # Project commands use the same generation as status. An explicit state still
        # pins archived round operations; controller commands always follow the watcher.
        controller_commands = {"status", "configure", "start", "stop", "run", "resume", "watch"}
        if args.command in controller_commands or (
            args.state is None and args.command not in {"init", "signal"}
        ):
            engine = active_trial(engine)
        stop = engine.directory / "stop.requested"
        if args.command == "configure":
            engine.configure(args.goal, args.daily_calls, args.max_pending)
            print(engine.load()["activity"])
        elif args.command in {"refresh", "init", "export", "issue", "publish-pr", "release"}:
            _handle_project_command(engine, args)
        elif args.command == "preview":
            print(engine.preview(args.round))
        elif args.command == "status":
            status = engine.status()
            if args.summary:
                state = engine.load()
                pending = [row for row in state["rounds"] if row["status"] == "pending"]
                print(
                    f"Background controller: {'running' if status['background_running'] else 'stopped'}.\n"
                    f"{status['activity']}\nWorktree: {status['worktree']}\nPending signals: {status['pending_signals']}. "
                    f"Unconfirmed checks: {len(state.get('inconclusive', {}))}. "
                    f"Model calls today: {status['agent_calls_today']}/{status['budget_limit']}."
                )
                if status["inspection_only"]:
                    print(status["inspection_only"])
                if status["structure_note"]:
                    print(status["structure_note"])
                print(f"Rounds to review: {len(pending)}")
                for row in pending:
                    summary = " ".join(row["summary"].split())
                    print(f"  {row['number']}. {summary}")
            else:
                print(json.dumps(status, indent=2, ensure_ascii=False))
        elif args.command == "signal":
            queued = engine.signal(args.id, args.kind, args.message)
            print("Signal queued." if queued else "Signal already recorded.")
        elif args.command == "resume":
            engine.resume()
            print(engine.load()["activity"])
        elif args.command == "start":
            if args.host and engine.load()["settings"].get("host", "codex") != args.host:
                raise LoopError(
                    "This trial uses another host. Select it in a new trial with 'init . --host "
                    + args.host
                    + "'."
                )
            if args.focus and engine.load().get("focus", "repairs") != args.focus:
                raise LoopError(
                    "This trial already has a different focus. Use 'beaverloop --state <new-directory> init . --focus "
                    + args.focus
                    + "' to keep both trials."
                )
            if args.state is None and engine.running() and not args.github:
                print(f"Controller already running for {engine.worktree}.")
            else:
                start(engine, stop, args.github)
            if args.state is None:
                print("Use 'beaverloop status --summary' from this project to see progress.")
        elif args.command == "stop":
            engine.load()
            stop.touch(exist_ok=True)
            print("Stop requested. The current attempt may finish.")
        elif args.command == "watch":
            watch(
                engine,
                stop,
                preserve_stop=args.preserve_stop,
                github=args.github,
                installation=_watch_installation(args.start_installation),
            )
        elif args.command == "run":
            if engine.running():
                raise BusyError("Stop the background controller before using run.")
            with engine.controller():
                settings = engine.load()["settings"]
                propose = host_proposer(settings.get("host", "codex"), settings["model"])
                while engine.step(propose):
                    pass
        else:
            if args.command == "reject" and not args.reason.strip():
                raise LoopError("Give a reason for rejecting the round.")
            engine.review(args.round, args.reason if args.command == "reject" else None)
            print(engine.load()["activity"])
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    except (LoopError, SandboxError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"beaverloop: {error}", file=sys.stderr)
        return 1
    return 0
