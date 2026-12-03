"""Recognize an isolated trial checkout and older linked trial worktrees."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path

from .project import LoopError, git, read_json, write_json

_MARKER = "beaverloop-state.json"


def _common_directory(repo: Path) -> Path:
    value = git(repo, "rev-parse", "--git-common-dir").removesuffix("\n")
    return (repo / value).resolve()


def _linked_metadata(worktree: Path) -> Path | None:
    marker = worktree / ".git"
    if worktree.name != "worktree" or marker.is_symlink() or not marker.is_file():
        return None
    metadata = Path(git(worktree, "rev-parse", "--absolute-git-dir").removesuffix("\n")).resolve()
    if metadata.parent != _common_directory(worktree) / "worktrees":
        return None
    backlink = metadata / "gitdir"
    if backlink.is_symlink() or not backlink.is_file():
        return None
    target = backlink.read_text().removesuffix("\n")
    return metadata if (metadata / target).resolve() == marker else None


def _checkout_metadata(worktree: Path) -> Path | None:
    marker = worktree / ".git"
    if worktree.name == "worktree" and not worktree.is_symlink() and not marker.is_symlink():
        if marker.is_dir() and not (marker / "commondir").exists():
            return marker
        return _linked_metadata(worktree)
    return None


def _private(path: Path, kind: Callable[[int], bool]) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return kind(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def _private_trial(directory: Path) -> bool:
    return (
        _private(directory, stat.S_ISDIR)
        and _private(directory / "signals", stat.S_ISDIR)
        and _private(directory / "state.json", stat.S_ISREG)
    )


def _matches_marker(marker: Path, directory: Path) -> bool:
    try:
        return _private(marker, stat.S_ISREG) and read_json(marker) == str(directory)
    except (OSError, ValueError):
        return False


def register_trial_worktree(worktree: Path, source: Path) -> None:
    directory = worktree.parent
    saved = directory / "state.json"
    if (saved.exists() or saved.is_symlink()) and not _private_trial(directory):
        return
    metadata = _checkout_metadata(worktree)
    if metadata is None:
        raise LoopError("Could not verify the isolated BeaverLoop checkout.")
    if metadata.parent != worktree and metadata.parent.parent != _common_directory(source):
        raise LoopError("Could not verify this trial's linked Git worktree.")
    marker = metadata / _MARKER
    if not _matches_marker(marker, directory):
        write_json(marker, str(directory))


def _legacy_default_trial(directory: Path, projects: Path, common: Path) -> bool:
    if directory.parent != projects.resolve() or not _private_trial(directory):
        return False
    try:
        state = read_json(directory / "state.json")
        repo = state.get("repo") if isinstance(state, dict) else None
        return isinstance(repo, str) and Path(repo).is_absolute() and _common_directory(Path(repo)) == common
    except (LoopError, OSError, ValueError):
        return False


def bound_trial(worktree: Path, projects: Path) -> Path | None:
    metadata = _checkout_metadata(worktree)
    if metadata is None:
        return None
    directory = worktree.parent
    marker = metadata / _MARKER
    if not (marker.exists() or marker.is_symlink()):
        if metadata.parent != worktree and _legacy_default_trial(directory, projects, metadata.parent.parent):
            return directory
        return None
    if not _matches_marker(marker, directory):
        raise LoopError("The BeaverLoop worktree registration is invalid. Start with the original --state.")
    if not _private_trial(directory):
        raise LoopError("The registered BeaverLoop trial state is missing or is not private.")
    return directory
