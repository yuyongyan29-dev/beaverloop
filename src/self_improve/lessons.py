"""Match published maintenance evidence to one proposal or review."""

from __future__ import annotations

import json
from fnmatch import fnmatchcase
from importlib.resources import files
from typing import Literal, TypedDict, cast


class Lesson(TypedDict):
    id: str
    decision: Literal["merge", "hold", "review"]
    kinds: list[str]
    paths: list[str]
    when: str
    evidence: list[str]
    sources: list[str]


def lessons_for(paths: list[str], kind: str, *, purpose: str = "") -> list[Lesson]:
    """Select conditional precedents from the installed package using metadata only."""
    document = json.loads(
        files("self_improve").joinpath("maintenance_lessons.json").read_text(encoding="utf-8")
    )
    if document["version"] != 1:
        raise ValueError("Unsupported maintenance lessons version.")
    lessons = cast(list[Lesson], document["lessons"])
    if len(paths) > 256 or max(len(kind), len(purpose)) > 96 or any(len(p) > 512 for p in paths):
        return [lesson for lesson in lessons if lesson["id"] == "review-large-scope"]
    triggers = {kind, purpose, "*"}
    return [
        lesson
        for lesson in lessons
        if triggers.intersection(lesson["kinds"])
        or any(fnmatchcase(path, pattern) for path in paths for pattern in lesson["paths"])
    ]
