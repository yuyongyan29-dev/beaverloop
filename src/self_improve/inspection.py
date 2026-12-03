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
    discover_entry,
    project_map,
)
from .project import LoopError, committed_target_entry, git, project_target


def default_state(repo: Path, revision: str = "HEAD") -> Path:
    root, _ = project_target(repo, revision)
    location = os.environ.get("XDG_STATE_HOME")
    directory = (
        Path(location)
        if location and Path(location).is_absolute()
        else Path.home() / ".local/state"
    )
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return directory / "beaverloop" / "projects" / key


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


def _discover(root: Path, base: str, entry: str | None = None) -> tuple[list[dict[str, Any]], str]:
    try:
        config = discover_config(root, base) if entry is None else discover_entry(root, base, entry)
        contracts = config["checks"]
        assert isinstance(contracts, list)
        return contracts, ""
    except LoopError as error:
        return [], str(error)


def _entry_evidence(
    root: Path, base: str, entry: str, original: list[dict[str, Any]]
) -> dict[str, object]:
    contracts = [check for check in original if entry in check["edit_paths"]]
    note = ""
    if not contracts:
        contracts, note = _discover(root, base, entry)
    return {
        "entry_candidate_checks": [check["id"] for check in contracts],
        "entry_discovery_note": note,
    }


def inspect_project(repo: Path, revision: str = "HEAD") -> dict[str, Any]:
    root, path = project_target(repo, revision)
    base, tree = _tree(root, revision)
    entry = committed_target_entry(root, base, path)
    contracts, reason = _discover(root, base)
    report = {
        **project_map(root, base),
        "repository": str(root),
        "selected_entry": entry,
        "candidate_checks": [check["id"] for check in contracts],
        "discovery_note": reason,
        "python": _architecture(root, base, tree),
    }
    if entry is not None:
        report.update(_entry_evidence(root, base, entry, contracts))
    return report


def inspection_text(report: dict[str, Any]) -> str:
    py = report["python"]
    lines = [
        f"{Path(report['repository']).name} @ {report['revision'][:12]}",
        f"Entry points ({report['entrypoint_count']}): "
        + (", ".join(report["entrypoints"]) or "none recognized"),
        f"Tests in this commit: {report['test_file_count']}. Candidate checks: {len(report['candidate_checks'])} (not run).",
    ]
    if entry := report.get("selected_entry"):
        lines[1:1] = [
            f"Selected entry: {entry}",
            f"Candidate checks linked to this entry: {len(report['entry_candidate_checks'])} (not run).",
        ]
        if note := report["entry_discovery_note"]:
            lines.insert(3, note)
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
