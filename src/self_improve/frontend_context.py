"""Load selected frontend references from a protected trial snapshot."""

from pathlib import Path, PurePosixPath

from .project import LoopError, content_at, resolved_project_path

_REFERENCE_TYPES = {".md", ".css", ".scss", ".html", ".js", ".jsx", ".ts", ".tsx", ".vue"}


def _reference_path(name: object) -> bool:
    if not isinstance(name, str) or "\\" in name or "\0" in name:
        return False
    path = PurePosixPath(name)
    return (
        not path.is_absolute()
        and path.as_posix() == name
        and path.suffix.lower() in _REFERENCE_TYPES
        and all(not part.startswith(".") for part in path.parts)
    )


def validate_references(value: object) -> list[str]:
    if not isinstance(value, list) or len(value) > 4 or not all(map(_reference_path, value)):
        raise LoopError("Choose up to four relative project docs, styles or frontend source files.")
    return list(dict.fromkeys(value))


def reference_target(root: Path | None, path: str) -> str:
    resolved = resolved_project_path(root, path)
    return resolved if _reference_path(resolved) else ""


def frontend_context(root: Path, paths: list[str]) -> dict[str, object]:
    references: list[dict[str, object]] = []
    missing = []
    for path in paths:
        try:
            target = reference_target(root, path)
            source = content_at(root, target) if target else None
        except (LoopError, OSError, ValueError):
            source = None
        if source is None:
            missing.append(path)
        else:
            excerpt = source[:3600]
            references.append({"path": path, "excerpt": excerpt, "truncated": excerpt != source})
    return {
        "status": "unconfirmed" if not references or missing else "available",
        "references": references,
        "unavailable": missing,
    }
