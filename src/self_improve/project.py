from __future__ import annotations

import fnmatch
import json
import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from io import BytesIO
from itertools import dropwhile
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, TypedDict

from .local_budget import LocalBudget, budgeted_run, storage_budget


class LoopError(RuntimeError):
    pass


class Change(TypedDict):
    path: str
    before: str | None
    after: str | None


MAX_SOURCE_BYTES = 128_000
MAX_TRIAL_SOURCE_BYTES = 250_000



def source_limit_for_existing(original_size: int) -> int:
    return MAX_TRIAL_SOURCE_BYTES if original_size > MAX_SOURCE_BYTES else MAX_SOURCE_BYTES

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


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    return env


def git(repo: Path, *args: str, budget: LocalBudget | None = None) -> str:
    return git_bytes(repo, *args, budget=budget).decode("utf-8")


def git_bytes(
    repo: Path, *args: str, input_data: bytes | None = None, budget: LocalBudget | None = None
) -> bytes:
    command = [
        "git", "--no-replace-objects", "-C", str(repo),
        "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args,
    ]
    if budget is None:
        result = subprocess.run(
            command, env=_git_env(), input=input_data, capture_output=True, timeout=60, check=False
        )
    else:
        result = budgeted_run(command, budget, env=_git_env(), input_data=input_data, timeout=60)
    if result.returncode:
        raise LoopError(result.stderr.decode(errors="replace").strip())
    return result.stdout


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


def _repository_root(directory: Path) -> Path:
    return Path(git(directory, "rev-parse", "--show-toplevel").strip()).resolve()


def _checkout_link(path: Path) -> bool:
    if path.is_symlink():
        return True
    if os.name != "nt":
        return False
    try:
        tag = getattr(path.lstat(), "st_reparse_tag", None)
        junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
        return isinstance(tag, int) and isinstance(junction, int) and tag == junction
    except (FileNotFoundError, NotADirectoryError):
        return False


def _linked_checkout_path(requested: Path) -> tuple[Path, Path] | None:
    for candidate in (*reversed(requested.parents), requested):
        if not _checkout_link(candidate):
            continue
        parent = candidate.parent.resolve()
        try:
            root = _repository_root(parent)
        except LoopError:
            continue
        path = parent / candidate.name / requested.relative_to(candidate)
        return root, path
    return None


def _committed_item(root: Path, revision: str, path: Path) -> str:
    name = path.relative_to(root).as_posix()
    rows = git(root, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", revision, "--", name)
    return next((row for row in rows.split("\0") if row.partition("\t")[2] == name), "")


def _find_committed_file(root: Path, base: str, path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if root not in candidate.parents:
            break
        item = _committed_item(root, base, candidate)
        if item.startswith(("100644 blob ", "100755 blob ")):
            return candidate
    return None


def _outer_entry_checkout(root: Path, revision: str, path: Path) -> Path | None:
    while root.parent != root:
        try:
            outer = _repository_root(root.parent)
        except LoopError:
            return None
        if outer not in root.parents:
            return None
        root = outer
        try:
            base = git(
                outer, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
            ).strip()
        except LoopError:
            continue
        if entry := _find_committed_file(outer, base, path):
            if entry != path:
                raise LoopError("The selected path is below a file in the specified commit.")
            return outer
    return None


def project_target(target: Path, revision: str = "HEAD") -> tuple[Path, Path]:
    requested = target.absolute()
    if linked := _linked_checkout_path(requested):
        root, path = linked
        return _outer_entry_checkout(root, revision, path) or root, path
    if requested.is_dir():
        path = directory = requested.resolve()
    else:
        path = requested.parent.resolve() / requested.name
        directory = next((parent for parent in path.parents if parent.is_dir()), path.parent)
    root = _repository_root(directory)
    if outer := _outer_entry_checkout(root, revision, path):
        return outer, path
    return root, path if path.is_relative_to(root) else directory


def committed_target_entry(root: Path, base: str, path: Path) -> str | None:
    if path == root:
        return None
    name = path.relative_to(root).as_posix()
    item = _committed_item(root, base, path)
    if item.startswith(("100644 blob ", "100755 blob ")):
        return name
    if path.is_dir() and path.resolve() == path and (not item or item.startswith("040000 tree ")):
        if _find_committed_file(root, base, path.parent):
            raise LoopError("The selected path is below a file in the specified commit.")
        return None
    raise LoopError(f"{name} is not a regular file in the selected commit.")


def require_committed_entry(repo: Path, base: str, name: str) -> None:
    try:
        committed_blobs(repo, base, {name})
    except LoopError as error:
        raise LoopError(f"{name} is not a regular file in the selected commit.") from error


def project_path_parts(name: str) -> tuple[str, ...]:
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
    return raw.parts


def safe_path(root: Path, name: str) -> Path:
    path = root
    for part in project_path_parts(name):
        path = path / part
        if path.is_symlink():
            raise LoopError(f"Symbolic link is outside the trial's editable scope: {name}")
    return path


def config_allows(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def resolved_project_path(root: Path | None, value: str) -> str:
    if root is None or Path(value).is_absolute():
        return ""
    try:
        return (root / value).resolve(strict=True).relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return ""


def content_at(root: Path, name: str, *, max_bytes: int = MAX_SOURCE_BYTES) -> str | None:
    path = safe_path(root, name)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > max_bytes:
        raise LoopError(f"Expected a small UTF-8 source file: {name}")
    with path.open(encoding="utf-8", newline="") as handle:
        return handle.read()


def trial_content_at(root: Path, name: str) -> str | None:
    return content_at(root, name, max_bytes=MAX_TRIAL_SOURCE_BYTES)

def invert_changes(changes: Iterable[Change]) -> list[Change]:
    return [
        {"path": change["path"], "before": change["after"], "after": change["before"]}
        for change in changes
    ]


def _mergeable_source(text: bytes, limit: int) -> bool:
    return len(text) <= limit and b"\0" not in text


def _merge_replay_text(path: str, current: str, before: str, after: str) -> str | None:
    inputs = [text.encode("utf-8") for text in (current, before, after)]
    limit = source_limit_for_existing(len(inputs[1]))
    if not all(_mergeable_source(item, limit) for item in inputs):
        return None
    with tempfile.TemporaryDirectory(prefix="beaverloop-replay-merge-") as isolated:
        labels = ("current", "before", "after")
        for label, contents in zip(labels, inputs, strict=True):
            (Path(isolated) / label).write_bytes(contents)
        result = subprocess.run(
            ["git", "merge-file", "--stdout", "--quiet", *labels],
            cwd=isolated, env=_git_env(), capture_output=True, timeout=5, check=False,
        )
    if 1 <= result.returncode <= 127:
        return None
    if result.returncode:
        raise LoopError(f"Git could not replay the changes to {path}. Exit {result.returncode}.")
    if len(result.stdout) > limit:
        return None
    return result.stdout.decode("utf-8")


def replay_changes(root: Path, original: list[Change]) -> tuple[list[Change], list[str]]:
    """Prepare a retained round against a private replay snapshot."""
    resolved: list[Change] = []
    conflicts: list[str] = []
    for change in original:
        path, before, after = change["path"], change["before"], change["after"]
        current = trial_content_at(root, path)
        if current == before:
            resolved.append(change)
            continue
        if current is None or before is None or after is None:
            conflicts.append(path)
            continue
        merged = _merge_replay_text(path, current, before, after)
        if merged is None or merged == current:
            conflicts.append(path)
            continue
        resolved.append({"path": path, "before": current, "after": merged})
    return resolved, sorted(conflicts)


def materialize(root: Path, changes: list[Change]) -> None:
    for change in changes:
        actual = trial_content_at(root, change["path"])
        if actual != change["before"] and actual != change["after"]:
            raise LoopError(f"Trial file changed outside the loop: {change['path']}")
    for change in changes:
        path = safe_path(root, change["path"])
        after = change["after"]
        if trial_content_at(root, change["path"]) == after:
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


def _blob_size(stream: BinaryIO, oid: str) -> int:
    header = stream.readline(150).split()
    if len(header) != 3 or header[:2] != [oid.encode(), b"blob"]:
        raise LoopError("The committed verification input is missing.")
    return int(header[2])


def _copy_blob(stream: BinaryIO, target: Path, oid: str, *, budget: LocalBudget) -> None:
    remaining = _blob_size(stream, oid)
    budget.check(remaining)
    with target.open("xb") as out:
        while remaining:
            block = stream.read(min(1024 * 1024, remaining))
            if not block:
                raise LoopError("Incomplete committed verification input.")
            out.write(block)
            remaining -= len(block)
    if stream.read(1) != b"\n":
        raise LoopError("Invalid committed verification input.")


def read_small_blobs(repo: Path, objects: dict[str, str]) -> Iterator[tuple[str, bytes]]:
    """Read a caller-bounded batch of Git blobs by object ID."""
    if not objects:
        return
    query = "".join(f"{oid}\n" for oid in objects.values()).encode("ascii")
    with BytesIO(git_bytes(repo, "cat-file", "--batch", input_data=query)) as stream:
        for name, oid in objects.items():
            size = _blob_size(stream, oid)
            payload = stream.read(size)
            if len(payload) != size or stream.read(1) != b"\n":
                raise LoopError("Invalid committed verification input.")
            yield name, payload


@contextmanager
def committed_snapshot(repo: Path, base: str) -> Iterator[Path]:
    """Read the chosen Git objects without checkout filters or persistent worktree registration."""
    entries = []
    links: dict[str, str] = {}
    for row in git(repo, "ls-tree", "--full-tree", "-rz", base).split("\0")[:-1]:
        header, name = row.split("\t", 1)
        mode, kind, oid = header.split()
        if kind != "blob" or mode not in {"100644", "100755", "120000"}:
            raise LoopError("Verification requires committed files or internal relative links.")
        if mode == "120000":
            links[name] = oid
        else:
            entries.append((name, mode, oid))
    with tempfile.TemporaryDirectory(prefix="self-improve-baseline-") as folder:
        root = Path(folder).resolve()
        budget = storage_budget(root)
        _materialize_committed_snapshot(repo, root, entries, links, budget)
        yield root


def _materialize_committed_snapshot(
    repo: Path, root: Path, entries: list[tuple[str, str, str]],
    links: dict[str, str], budget: LocalBudget,
) -> None:
    with tempfile.TemporaryFile(dir=root) as objects, tempfile.TemporaryFile(dir=root) as blobs:
        objects.writelines((oid + "\n").encode() for _, _, oid in entries)
        objects.seek(0)
        proc = budgeted_run(
            ["git", "-C", str(repo), "cat-file", "--batch"], budget,
            stdin=objects, stdout=blobs, env=_git_env(), timeout=60,
        )
        if proc.returncode:
            raise LoopError("Git could not read the committed verification inputs.")
        blobs.seek(0)
        for name, mode, oid in entries:
            target = safe_path(root, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_blob(blobs, target, oid, budget=budget)
            target.chmod(int(mode, 8) & 0o777)
        _copy_snapshot_links(repo, root, links)


def _committed_links(root: Path, names: set[str]) -> dict[str, str]:
    if not (root / ".git").exists():
        return {}  # Isolated fixtures have no committed links to preserve.
    links = {}
    for row in git(root, "ls-tree", "-rz", "HEAD").split("\0"):
        if row.startswith("120000 blob "):
            header, _, name = row.partition("\t")
            if name in names:
                links[name] = header.split()[2]
    return links


def _snapshot_link_value(target: Path, path: Path, value: str) -> str:
    relative = PurePosixPath(value)
    lexical_target = Path(os.path.normpath(path.parent / value))
    if (
        not value
        or relative.is_absolute()
        or ".." in dropwhile(lambda part: part == "..", relative.parts)
        or not lexical_target.is_relative_to(target)
    ):
        raise LoopError(f"Snapshot link points outside the project: {path.relative_to(target)}")
    return value


def _copy_snapshot_links(root: Path, target: Path, links: dict[str, str]) -> None:
    destinations = {}
    for name, object_id in links.items():
        path = safe_path(target, name)
        destinations[path] = _snapshot_link_value(target, path, git(root, "cat-file", "blob", object_id))
    for path, value in destinations.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(value)
    for path in destinations:
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise LoopError(f"Snapshot link cannot be resolved: {path.relative_to(target)}") from error
        if not resolved.is_relative_to(target):
            raise LoopError(f"Snapshot link points outside the project: {path.relative_to(target)}")


@contextmanager
def snapshot(root: Path, names: set[str]) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="self-improve-snapshot-") as temporary:
        target = Path(temporary).resolve()
        budget = storage_budget(target)
        links = _committed_links(root, names)
        for name in sorted(names - links.keys()):
            source = safe_path(root, name)
            if not source.exists():
                continue
            if not source.is_file():
                raise LoopError(f"Only ordinary tracked files are supported: {name}")
            destination = safe_path(target, name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            metadata = source.stat()
            budget.check(metadata.st_size)
            shutil.copyfile(source, destination)
            os.chmod(destination, metadata.st_mode & 0o777)
        _copy_snapshot_links(root, target, links)
        yield target
