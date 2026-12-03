"""Read a committed project without executing its code or creating a trial."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from itertools import islice
from pathlib import Path
from typing import Any

from .architecture import analyze_python
from .discovery import (
    _MAX_CONTEXT,
    _MAX_SCAN_BYTES,
    _discover_config,
    _discover_page,
    _html_entry,
    _ordinary,
    _project_map,
    _source,
    _tree,
)
from .project import LoopError, committed_target_entry, project_target, read_small_blobs
from .trial_location import bound_trial


def project_states_directory() -> Path:
    location = os.environ.get("XDG_STATE_HOME")
    directory = (
        Path(location)
        if location and Path(location).is_absolute()
        else Path.home() / ".local/state"
    )
    return directory / "beaverloop" / "projects"


def default_state(repo: Path, revision: str = "HEAD", *, reenter: bool = False) -> Path:
    root, _ = project_target(repo, revision)
    projects = project_states_directory()
    if reenter and (directory := bound_trial(root, projects)):
        return directory
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return projects / key


def _python_files(tree: dict[str, tuple[str, int]]) -> Iterator[tuple[str, int]]:
    for name, (mode, size) in sorted(tree.items()):
        if name.endswith(".py") and _ordinary(mode) and _source(name):
            yield name, size


def _architecture_inputs(
    files: list[tuple[str, int]], objects: dict[str, str]
) -> Iterator[tuple[str, str]]:
    total = 0
    for name, size in files:
        if size <= _MAX_CONTEXT and total + size <= _MAX_SCAN_BYTES:
            total += size
            yield name, objects[name]


def _architecture_sources(
    root: Path, tree: dict[str, tuple[str, int]], objects: dict[str, str]
) -> tuple[dict[str, str], int]:
    files = list(_python_files(tree))
    candidates = _architecture_inputs(files, objects)
    sources: dict[str, str] = {}
    while batch := dict(islice(candidates, 350 - len(sources))):
        for name, contents in read_small_blobs(root, batch):
            try:
                sources[name] = contents.decode("utf-8")
            except UnicodeDecodeError:
                continue
    return sources, len(files) - len(sources)


def _discover(
    root: Path,
    base: str,
    tree: dict[str, tuple[str, int]],
    sources: dict[str, str],
    entry: str | None = None,
) -> tuple[list[str], str]:
    try:
        if entry is not None and _html_entry(entry):
            config = _discover_page(root, base, entry)
        else:
            config = _discover_config(root, base, tree, sources, entry=entry)
        contracts = config["checks"]
        assert isinstance(contracts, list)
        return [check["id"] for check in contracts], str(config.get("discovery_note", ""))
    except LoopError as error:
        return [], str(error)


def inspect_project(repo: Path, revision: str = "HEAD") -> dict[str, Any]:
    root, path = project_target(repo, revision)
    base, tree, objects = _tree(root, revision)
    entry = committed_target_entry(root, base, path)
    sources, omitted_files = _architecture_sources(root, tree, objects)
    architecture = {**analyze_python(sources), "omitted_files": omitted_files}
    contracts, reason = _discover(root, base, tree, sources)
    report = {
        **_project_map(root, base, tree),
        "repository": str(root),
        "selected_entry": entry,
        "candidate_checks": contracts,
        "discovery_note": reason,
        "python": architecture,
    }
    if entry is not None:
        checks, note = _discover(root, base, tree, sources, entry)
        report.update(entry_candidate_checks=checks, entry_discovery_note=note)
    return report


def _entry_text(report: dict[str, Any]) -> list[str]:
    if not (entry := report.get("selected_entry")):
        return []
    lines = [
        f"Selected entry: {entry}",
        f"Candidate checks linked to this entry: {len(report['entry_candidate_checks'])} (not run).",
    ]
    if note := report["entry_discovery_note"]:
        lines.append(note)
    return lines


def inspection_text(report: dict[str, Any]) -> str:
    py = report["python"]
    lines = [
        f"{Path(report['repository']).name} @ {report['revision'][:12]}",
        *_entry_text(report),
        f"Entry points ({report['entrypoint_count']}): "
        + (", ".join(report["entrypoints"]) or "none recognized"),
        f"Tests in this commit: {report['test_file_count']}. Candidate checks: {len(report['candidate_checks'])} (not run).",
    ]
    if report["discovery_note"] and report["discovery_note"] != report.get("entry_discovery_note"):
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
