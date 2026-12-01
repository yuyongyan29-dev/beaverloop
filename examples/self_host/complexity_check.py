"""Freeze a changed-file complexity check from committed source."""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
from pathlib import Path, PurePosixPath

SOURCE = Path(__file__).resolve().parents[2]
TRUSTED_FILES = ("maintenance/audit.py", "src/self_improve/architecture.py")


def git(repo: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
    )
    return subprocess.check_output(
        ["git", "--literal-pathspecs", "-C", str(repo), *args], env=env, timeout=15
    )


def commit(repo: Path, revision: str) -> str:
    return git(repo, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode().strip()


def committed_file(repo: Path, revision: str, path: str) -> str:
    entry = git(repo, "ls-tree", "-z", "--full-tree", revision, "--", path)
    metadata, _, filename = entry.rstrip(b"\0").partition(b"\t")
    mode, kind, oid = (metadata.split() or [b"", b"", b""])
    if filename != path.encode() or mode not in {b"100644", b"100755"} or kind != b"blob":
        raise ValueError(f"{path} must be a regular file in {revision}.")
    object_id = oid.decode("ascii")
    if int(git(repo, "cat-file", "-s", object_id)) > 256_000:
        raise ValueError(f"{path} exceeds the frozen source size limit.")
    return git(repo, "cat-file", "blob", object_id).decode("utf-8-sig")


def freeze_check(repo: Path, revision: str, filename: str) -> dict[str, object]:
    path = PurePosixPath(filename)
    if not valid_target(path, filename):
        raise ValueError("Choose a relative Python file with a canonical repository path.")
    base = commit(repo, revision)
    before = committed_file(repo, base, filename)
    ast.parse(before, filename=filename)
    trusted = commit(SOURCE, "HEAD")
    sources = {name: committed_file(SOURCE, trusted, name) for name in TRUSTED_FILES}
    probe = committed_file(SOURCE, trusted, "examples/self_host/complexity_probe.py")
    saved = repr((filename, before, sources))
    return {
        "id": "python-maintainability",
        "on": ["*"],
        "argv": ["python3", "-I", "-S", "-B", "-"],
        "stdin": f"{probe}\nraise SystemExit(check(*{saved}))\n",
        "stdout": "PASS\n",
        "inconclusive_exit": 77,
        "edit_paths": [filename],
    }


def valid_target(path: PurePosixPath, filename: str) -> bool:
    return (
        path.suffix == ".py"
        and not path.is_absolute()
        and path.as_posix() == filename
        and not any(part.casefold() in {"..", ".git"} for part in path.parts)
        and "\\" not in filename
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, help="Checkout of the project to verify.")
    parser.add_argument("revision", help="Commit used to initialize the trial.")
    parser.add_argument("path", help="One Python implementation file, relative to that checkout.")
    args = parser.parse_args()
    try:
        print(json.dumps(freeze_check(args.repo, args.revision, args.path)))
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{error}\n")
