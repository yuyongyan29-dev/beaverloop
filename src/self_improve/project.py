from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, TypedDict


class LoopError(RuntimeError):
    pass


class Change(TypedDict):
    path: str
    before: str | None
    after: str | None


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    result = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(repo),
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            *args,
        ],
        env=env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise LoopError(result.stderr.decode(errors="replace").strip())
    return result.stdout.decode("utf-8")


def committed_blobs(repo: Path, revision: str, names: set[str]) -> dict[str, tuple[str, int]]:
    """Return the object ID and byte count of each explicitly named ordinary file."""
    if not names:
        return {}
    rows = git(
        repo, "--literal-pathspecs", "ls-tree", "--full-tree", "-lz", revision, "--", *sorted(names)
    )
    files = {}
    for row in rows.split("\0"):
        if row.startswith(("100644 blob ", "100755 blob ")):
            metadata, name = row.split("\t", 1)
            _, _, oid, size = metadata.split()
            files[name] = (oid, int(size))
    missing = names - files.keys()
    if missing:
        raise LoopError("Expected ordinary committed files: " + ", ".join(sorted(missing)))
    return files


def safe_path(root: Path, name: str) -> Path:
    raw = PurePosixPath(name)
    if (
        raw.is_absolute()
        or raw.as_posix() != name
        or not raw.parts
        or any(part.casefold() in {"..", ".git"} for part in raw.parts)
        or "\\" in name
        or "\x00" in name
    ):
        raise LoopError(f"Invalid project path: {name!r}")
    path = root
    for part in raw.parts:
        path = path / part
        if path.is_symlink():
            raise LoopError(f"Symbolic link is outside the trial's editable scope: {name}")
    return path


def config_allows(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def content_at(root: Path, name: str) -> str | None:
    path = safe_path(root, name)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 128_000:
        raise LoopError(f"Expected a small UTF-8 source file: {name}")
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def materialize(root: Path, changes: list[Change]) -> None:
    for change in changes:
        actual = content_at(root, change["path"])
        if actual != change["before"] and actual != change["after"]:
            raise LoopError(f"Trial file changed outside the loop: {change['path']}")
    for change in changes:
        path = safe_path(root, change["path"])
        after = change["after"]
        if content_at(root, change["path"]) == after:
            continue
        if after is None:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
        fd, temporary = tempfile.mkstemp(prefix=".trial-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(after)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, mode)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def tracked(repo: Path, revision: str) -> list[str]:
    return [
        name
        for name in git(repo, "ls-tree", "-r", "--name-only", "-z", revision).split("\0")
        if name
    ]


@contextmanager
def snapshot(root: Path, names: set[str]) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="self-improve-snapshot-") as temporary:
        target = Path(temporary).resolve()
        for name in sorted(names):
            source = safe_path(root, name)
            if not source.exists():
                continue
            if not source.is_file():
                raise LoopError(f"Only ordinary tracked files are supported: {name}")
            destination = safe_path(target, name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            os.chmod(destination, source.stat().st_mode & 0o777)
        yield target
