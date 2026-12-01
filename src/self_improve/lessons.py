"""Match published maintenance evidence to one proposal or review."""

from __future__ import annotations

import json
from fnmatch import fnmatchcase
from importlib.resources import files
from typing import Literal, TypedDict, cast

MAX_PROPOSAL_LESSON_BYTES = 10_000


class Lesson(TypedDict):
    id: str
    decision: Literal["merge", "hold", "review"]
    kinds: list[str]
    paths: list[str]
    when: str
    evidence: list[str]
    sources: list[str]


def _within_scope(paths: list[str], kind: str, purpose: str) -> bool:
    return (
        len(paths) <= 256
        and max(len(kind), len(purpose)) <= 96
        and all(len(p) <= 512 for p in paths)
    )


def _applies(lesson: Lesson, paths: list[str], triggers: set[str]) -> bool:
    return bool(triggers.intersection(lesson["kinds"])) or any(
        fnmatchcase(path, pattern) for path in paths for pattern in lesson["paths"]
    )


def lessons_for(
    paths: list[str], kind: str, *, purpose: str = "", visual_review: bool = False
) -> list[Lesson]:
    """Select conditional precedents from the installed package using metadata only."""
    document = json.loads(
        files("self_improve").joinpath("maintenance_lessons.json").read_text(encoding="utf-8")
    )
    if document["version"] != 1:
        raise ValueError("Unsupported maintenance lessons version.")
    catalog = {lesson["id"]: lesson for lesson in cast(list[Lesson], document["lessons"])}
    if _within_scope(paths, kind, purpose):
        triggers = {kind, purpose, "*"}
        if visual_review:
            triggers.add("visual-review")
        matched = [lesson for lesson in catalog.values() if _applies(lesson, paths, triggers)]
        size = len(json.dumps(matched, ensure_ascii=False).encode("utf-8"))
        if size < MAX_PROPOSAL_LESSON_BYTES:
            return matched
    return [catalog["review-large-scope"]]
