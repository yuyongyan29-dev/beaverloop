"""Replay the recorded Zod candidates through BeaverLoop and the real Zod API."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from self_improve.delivery import export_reviewed
from self_improve.engine import Engine
from self_improve.project import git

if TYPE_CHECKING:
    from self_improve.agent import Proposer

SAMPLE = Path(__file__).resolve().parent
REVISION = "19c40d2072288b4cafec851e9d056a72a88e5973"
PROCESSOR = "packages/zod/src/v4/core/json-schema-processors.ts"


def prepare(source: Path, project: Path, config: Path) -> None:
    archive = subprocess.check_output(
        ["git", "-C", str(source), "archive", REVISION, "packages/zod/src", "LICENSE"],
        timeout=60,
    )
    project.mkdir()
    subprocess.run(["tar", "-x", "-C", str(project)], input=archive, timeout=60, check=True)
    (project / "package.json").write_text('{"type":"module","private":true}\n', encoding="utf-8")
    git(project, "init", "-q", "--template=")
    git(project, "add", ".")
    git(
        project, "-c", "user.name=Trial", "-c", "user.email=trial@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
        "commit", "-qm", "Freeze isolated Zod source",
    )
    config.write_bytes(
        subprocess.check_output([sys.executable, "-I", str(SAMPLE / "config.py")], timeout=30)
    )


def apply_patch(project: Path, number: int) -> None:
    git(project, "apply", str(SAMPLE / f"round-{number}.patch"))


def verify(project: Path, checks: list[dict], stage: str, expected: tuple[int, int]) -> str:
    outputs = []
    for check, code in zip(checks, expected, strict=True):
        result = subprocess.run(
            check["argv"], input=check["stdin"], cwd=project, text=True,
            capture_output=True, check=False, timeout=30,
        )
        output = result.stdout.strip()
        prefix = "OK" if code == 0 else "FAIL "
        matches = result.stdout == check["stdout"] if code == 0 else output.startswith(prefix)
        if result.returncode != code or not matches:
            raise RuntimeError(
                f"{stage}, {check['id']}: expected exit {code}, got exit {result.returncode}. "
                f"Output: {output or result.stderr.strip()}"
            )
        print(f"{stage} | {check['id']}: {prefix.strip()}", flush=True)
        outputs.append(output)
    return outputs[-1]


def recorded(project: Path, checks: list[str], summary: str) -> Proposer:
    content = (project / PROCESSOR).read_text(encoding="utf-8")

    def propose(context: dict[str, object], _timeout: int) -> dict:
        if context["protected_checks"] != checks:
            raise RuntimeError(f"{summary}: expected the saved checks {checks}.")
        return {"summary": summary, "files": {PROCESSOR: content}}

    return propose


def replay(source: Path, scratch: Path) -> None:
    project, config = scratch / "project", scratch / "checks.json"
    prepare(source, project, config)
    checks = json.loads(config.read_text(encoding="utf-8"))["checks"]
    verify(project, checks, "Baseline", (1, 1))

    proposal = scratch / "proposal"
    shutil.copytree(project, proposal, ignore=shutil.ignore_patterns(".git"))
    apply_patch(proposal, 2)
    verify(proposal, checks, "Pattern-only proposal", (1, 0))
    regressing = recorded(proposal, ["tuple"], "Pattern fix that loses the tuple repair")

    git(proposal, "apply", "-R", str(SAMPLE / "round-2.patch"))
    apply_patch(proposal, 1)
    first = recorded(proposal, [], "Restore empty tuple schemas")
    apply_patch(proposal, 2)
    second = recorded(proposal, ["tuple"], "Preserve tuples and emit string patterns")

    engine = Engine(scratch / "trial")
    engine.initialize(project, config, "HEAD")
    with engine.controller():
        while engine.step(first):
            pass
    engine.review(1, None)
    observed = verify(engine.worktree, checks, "Round 1", (0, 1))
    engine.signal("observed-pattern", "schema.pattern", observed)

    with engine.controller():
        engine.step(regressing)
    rejected = engine.load()
    if len(rejected["rounds"]) != 1 or not any(
        "Independent check failed: tuple." in item for item in rejected["failure_notes"].values()
    ):
        raise RuntimeError("BeaverLoop did not reject the proposal that broke the tuple check.")
    verify(engine.worktree, checks, "After rejection", (0, 1))

    with engine.controller():
        engine.step(second)
    engine.review(2, None)
    verify(engine.worktree, checks, "Round 2", (0, 0))
    exported = export_reviewed(engine, scratch / "export")
    verify(exported, checks, "Export", (0, 0))
    if git(exported, "rev-list", "--count", "HEAD").strip() != "3":
        raise RuntimeError("Expected the frozen baseline and two reviewed commits in the local export.")
    if git(project, "status", "--porcelain"):
        raise RuntimeError("The isolated source checkout changed.")
    print("Two reviewed commits exported. Isolated source checkout clean. No model calls.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help=f"A local Zod repository with {REVISION}.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="beaverloop-zod-replay-") as directory:
        replay(args.source.resolve(), Path(directory).resolve())


if __name__ == "__main__":
    main()
