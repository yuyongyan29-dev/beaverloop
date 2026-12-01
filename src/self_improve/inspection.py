"""Read a committed project without executing its code or creating a trial."""

from __future__ import annotations

import hashlib
import os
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


def default_state(repo: Path) -> Path:
    root = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    location = os.environ.get("XDG_STATE_HOME")
    directory = (
        Path(location)
        if location and Path(location).is_absolute()
        else Path.home() / ".local/state"
    )
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:20]
    return directory / "beaverloop" / "projects" / key


def inspect_project(repo: Path, revision: str = "HEAD") -> dict[str, Any]:
    root = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    base, tree = _tree(root, revision)
    mapping = project_map(root, base)
    sources: dict[str, str] = {}
    skipped = 0
    total = 0
    for name, (mode, size) in sorted(tree.items()):
        if not (_ordinary(mode) and _source(name) and name.endswith(".py")):
            continue
        if size > _MAX_CONTEXT or total + size > _MAX_SCAN_BYTES or len(sources) >= 350:
            skipped += 1
            continue
        total += size
        try:
            sources[name] = git(root, "cat-file", "blob", f"{base}:{name}")
        except UnicodeDecodeError:
            skipped += 1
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
        "candidate_checks": checks,
        "discovery_note": reason,
        "python": {**analyze_python(sources), "omitted_files": skipped},
    }


def inspection_text(report: dict[str, Any]) -> str:
    py = report["python"]
    lines = [
        f"{Path(report['repository']).name} @ {report['revision'][:12]}",
        f"Entry points ({report['entrypoint_count']}): "
        + (", ".join(report["entrypoints"]) or "none recognized"),
        f"Tests in this commit: {report['test_file_count']}. Candidate checks: {len(report['candidate_checks'])} (not run).",
    ]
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
