"""Prepare the local two-commit Linkding revision benchmark without editing the source checkout."""

import argparse
import shutil
from pathlib import Path

from check import REVISION

from self_improve.project import git, write_json

EXAMPLE = Path(__file__).resolve().parent
SERVICE = "bookmarks/services/bookmarks.py"
BULK_HELPER = "    _update_archive_state(bookmarks, is_archived)\n\n\ndef _update_archive_state"
BULK_REGRESSION = (
    "    bookmarks.update(is_archived=is_archived, date_modified=timezone.now())"
    "\n\n\ndef _update_archive_state"
)


def commit(repo, message):
    git(repo, "add", "-f", ".beaverloop-proof", SERVICE)
    git(repo, "-c", "user.name=BeaverLoop Benchmark", "-c", "user.email=bench@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").strip()


def config():
    return {
        "goal": (
            "Change a bookmark's state and advance its modification time on a real archive or restore. "
            "A repeat after the stored state already changed must preserve the first modification time "
            "and any later edits, including when the other request used the bulk route."
        ),
        "allow": [SERVICE],
        "max_calls_per_day": 4,
        "agent_timeout": 160,
        "check_timeout": 45,
        "checks": [
            {
                "id": name, "on": signals, "focus": focus,
                "argv": ["python3", "-I", ".beaverloop-proof/probe.py", mode],
                "edit_paths": [SERVICE], "stdout": "OK\n", "inconclusive_exit": 77,
            }
            for name, mode, signals, focus in (
                ("bulk-no-op", "bulk", ["startup", "revision"], "architecture"),
                ("overlapping-archive", "overlap", ["startup"], "database"),
            )
        ],
    }


def prepare(source, dependencies, output):
    if any(output == root or root in output.parents for root in (source, EXAMPLE.parents[1])):
        raise ValueError("Use an output directory outside the source checkout and BeaverLoop.")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    repo = output / "source"
    git(output, "clone", "--no-local", "--no-checkout", "--", str(source), str(repo))
    git(repo, "checkout", "-q", "--detach", REVISION)
    git(repo, "remote", "remove", "origin")
    git(repo, "apply", str(EXAMPLE / "reviewed.patch"))
    git(repo, "apply", "--unidiff-zero", str(EXAMPLE / "next-round.patch"))

    proof = repo / ".beaverloop-proof"
    proof.mkdir()
    shutil.copyfile(EXAMPLE / "check.py", proof / "check.py")
    shutil.copyfile(EXAMPLE / "benchmark_probe.py", proof / "probe.py")
    shutil.copyfile(dependencies, proof / "deps.zip")
    initial = commit(repo, "Set up frozen Linkding request checks")

    git(repo, "apply", "--unidiff-zero", str(EXAMPLE / "overlap-round.patch"))
    service = repo / SERVICE
    contents = service.read_text()
    if contents.count(BULK_HELPER) != 1:
        raise ValueError("The approved overlap patch no longer has the expected bulk call.")
    service.write_text(contents.replace(BULK_HELPER, BULK_REGRESSION))
    successor = commit(repo, "Adopt the overlap fix with a controlled bulk regression")

    write_json(output / "config.json", config())
    write_json(output / "signals.json", [
        None,
        {"id": "new-committed-source", "kind": "revision", "revision": successor,
         "message": "Check the new committed version."},
        None,
    ])
    return initial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Local checkout of the documented Linkding revision.")
    parser.add_argument("dependencies", type=Path, help="Frozen Python package directory as a ZIP.")
    parser.add_argument("output", type=Path, help="Unused external directory.")
    args = parser.parse_args()
    print(prepare(args.source.resolve(strict=True), args.dependencies.resolve(strict=True), args.output.resolve()))


if __name__ == "__main__":
    main()
