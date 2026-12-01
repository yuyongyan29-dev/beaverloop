"""Read a committed project without executing its code or creating a trial."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .architecture import analyze_python
from .discovery import (
    _MAX_CONTEXT,
    _MAX_SCAN_BYTES,
    _ordinary,
    _source,
    _tree,
    discover_config,
    project_map,
)
from .project import LoopError, git


def _project_root(directory: Path) -> Path:
    return Path(git(directory, "rev-parse", "--show-toplevel").strip()).resolve()


def default_state(repo: Path) -> Path:
    root = _project_root(repo)
    location = os.environ.get("XDG_STATE_HOME")
    directory = (
        Path(location)
        if location and Path(location).is_absolute()
        else Path.home() / ".local/state"
    )
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return directory / "beaverloop" / "projects" / key


def _entry_file(target: Path, root: Path, tree: dict[str, tuple[str, int]]) -> str:
    name = (target.parent.resolve() / target.name).relative_to(root).as_posix()
    if not _ordinary(tree.get(name, ("", 0))[0]):
        raise LoopError(f"{name} is not a regular file in the selected commit.")
    return name


def _python_files(tree: dict[str, tuple[str, int]]) -> Iterator[tuple[str, int]]:
    for name, (mode, size) in sorted(tree.items()):
        if name.endswith(".py") and _ordinary(mode) and _source(name):
            yield name, size


def _architecture(root: Path, base: str, tree: dict[str, tuple[str, int]]) -> dict[str, Any]:
    sources: dict[str, str] = {}
    skipped = 0
    total = 0
    for name, size in _python_files(tree):
        if size > _MAX_CONTEXT or total + size > _MAX_SCAN_BYTES or len(sources) >= 350:
            skipped += 1
            continue
        total += size
        try:
            sources[name] = git(root, "cat-file", "blob", f"{base}:{name}")
        except UnicodeDecodeError:
            skipped += 1
    return {**analyze_python(sources), "omitted_files": skipped}


def inspect_project(repo: Path, revision: str = "HEAD") -> dict[str, Any]:
    location = repo if repo.is_dir() else repo.parent
    root = _project_root(location)
    base, tree = _tree(root, revision)
    entry = _entry_file(repo, root, tree) if location != repo else None
    mapping = project_map(root, base)
    checks: list[str] = []
    reason = ""
    try:
        config = discover_config(root, base)
        contracts = config["checks"]
        assert isinstance(contracts, list)
        checks = [check["id"] for check in contracts]
    except LoopError as error:
        reason = str(error)
    return {
        **mapping,
        "repository": str(root),
        "selected_entry": entry,
        "candidate_checks": checks,
        "discovery_note": reason,
        "python": _architecture(root, base, tree),
    }


def inspection_text(report: dict[str, Any]) -> str:
    py = report["python"]
    lines = [
        f"{Path(report['repository']).name} @ {report['revision'][:12]}",
        f"Entry points ({report['entrypoint_count']}): "
        + (", ".join(report["entrypoints"]) or "none recognized"),
        f"Tests in this commit: {report['test_file_count']}. Candidate checks: {len(report['candidate_checks'])} (not run).",
    ]
    if entry := report.get("selected_entry"):
        lines.insert(1, f"Selected entry: {entry}")
    if report["discovery_note"]:
        lines.append(report["discovery_note"])
    if report["omitted_package_manifests"]:
        lines.append(
            f"Package manifests omitted by count, size or format: {report['omitted_package_manifests']}."
        )
    lines.append(
        f"Python implementation modules parsed: {py['modules_analyzed']}. "
        f"Unparsed: {len(py['unparsed'])}. Omitted by size, encoding or scan limit: {py['omitted_files']}."
    )
    for group in py["cycles"]:
        lines.append("Import cycle involving: " + ", ".join(group))
    for item in py["hotspots"]:
        lines.append(
            f"{item['path']}:{item['line']}  {item['qualname']} ({item['decisions']} decisions)"
        )
    return "\n".join(lines)
