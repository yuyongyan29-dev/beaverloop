"""Exercise the public commands with a selected host and real report output."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from self_improve.agent import SUPPORTED_HOSTS
from self_improve.engine import Engine
from self_improve.project import git, snapshot
from self_improve.sandbox import run_probe


def settle(engine: Engine) -> dict:
    limit = time.monotonic() + 300
    while time.monotonic() < limit:
        data = engine.status()
        if not data["background_running"]:
            raise RuntimeError(data["activity"])
        if data["pending_signals"] == 0:
            return data
        time.sleep(0.5)
    raise TimeoutError(f"The controller did not settle: {engine.status()}")


def observe(engine: Engine, mode: str) -> str:
    with snapshot(engine.worktree, {"report.py", "probe.py"}) as root:
        result = run_probe(root, ("python3", "probe.py", mode), "", 20)
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=SUPPORTED_HOSTS, default="codex")
    parser.add_argument("--model", help="Use a model available in the selected host.")
    args = parser.parse_args()

    sample = Path(__file__).resolve().parent
    root = Path(tempfile.mkdtemp(prefix="self-improve-demo-")).resolve()
    project = root / "project"
    shutil.copytree(sample / "project", project, ignore=shutil.ignore_patterns("__pycache__"))
    git(project, "init", "-q")
    git(project, "add", ".")
    git(
        project,
        "-c",
        "user.name=Report Demo",
        "-c",
        "user.email=demo@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "Report demo baseline",
    )
    baseline = git(project, "rev-parse", "HEAD")
    config = json.loads((sample / "config.json").read_text(encoding="utf-8"))
    config["model"] = args.model
    config_path = root / "config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    engine = Engine(root / "trial")
    engine.initialize(project, config_path, "HEAD", host=args.host)
    command = [sys.executable, "-m", "self_improve", "--state", str(engine.directory)]
    print(f"Demo results will stay in {root}", flush=True)
    subprocess.run([*command, "start"], check=True)
    try:
        first = settle(engine)
        if len(first["rounds"]) != 1 or observe(engine, "normal") != "OK\n":
            raise RuntimeError(f"The first round did not converge: {first}")
        engine.signal("normal", "report.normal", "A normal report was produced correctly.")
        normal = settle(engine)
        if len(normal["rounds"]) != 1 or normal["agent_calls_today"] != first["agent_calls_today"]:
            raise RuntimeError(f"The normal path started another attempt: {normal}")
        print("Normal path: one correct file, no new model calls.", flush=True)
        event = json.loads(observe(engine, "observe-retry"))
        engine.signal("retry", event["kind"], event["message"])
        if engine.signal("retry", event["kind"], event["message"]):
            raise RuntimeError("The replayed event was queued twice.")
        second = settle(engine)
        if len(second["rounds"]) != 2:
            raise RuntimeError(f"The second round did not converge: {second}")
        if observe(engine, "normal") != "OK\n" or observe(engine, "retry") != "OK\n":
            raise RuntimeError("Normal and retry checks must both pass.")
        if (
            git(project, "status", "--porcelain")
            or git(project, "rev-parse", "HEAD") != baseline
            or git(engine.worktree, "rev-parse", "HEAD") != baseline
        ):
            raise RuntimeError("The original checkout or trial commit changed.")
        print(
            "Retry path: two verified rounds, one file per request, original checkout and Git HEAD unchanged."
        )
    finally:
        subprocess.run([*command, "stop"], check=True)


if __name__ == "__main__":
    main()
