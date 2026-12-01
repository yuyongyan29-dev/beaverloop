"""Read root pytest collection conventions from committed text without loading project hooks."""

from __future__ import annotations

import configparser
import fnmatch
import shlex
import tomllib
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from .project import LoopError

CONFIGS = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)
_DEFAULT = ("test_*.py", "*_test.py")


@dataclass(frozen=True)
class PytestLayout:
    declared: bool = False
    patterns: tuple[str, ...] = _DEFAULT
    directories: tuple[str, ...] = ()

    def selected(self, name: str) -> bool:
        path = PurePosixPath(name)
        return (
            name.endswith(".py")
            and self._in_testpaths(path)
            and any(path.match(pattern) for pattern in self.patterns)
        )

    def _in_testpaths(self, path: PurePosixPath) -> bool:
        if not self.directories:
            return True
        return any(
            fnmatch.fnmatchcase(p.as_posix(), pattern.removeprefix("./").rstrip("/"))
            for p in (path, *path.parents)
            for pattern in self.directories
        )

    def applies(self, name: str, files: Collection[str]) -> bool:
        return self.declared or any(
            (p / "conftest.py").as_posix() in files for p in PurePosixPath(name).parents
        )


def _options(name: str, text: str) -> dict[str, Any] | None:
    if name.endswith(".toml"):
        data = tomllib.loads(text)
        if name != "pyproject.toml":
            return dict(data.get("pytest", {}))
        raw = data.get("tool", {}).get("pytest")
        return raw.get("ini_options", raw) if isinstance(raw, dict) else None
    ini = configparser.RawConfigParser(strict=False)
    ini.read_string(text)
    section = "tool:pytest" if name == "setup.cfg" else "pytest"
    if ini.has_section(section):
        return dict(ini.items(section))
    return {} if name.endswith("pytest.ini") else None


def _patterns(value: Any) -> tuple[str, ...]:
    items = shlex.split(value) if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(
        isinstance(p, str) and p.strip() for p in items
    ):
        raise ValueError("python_files requires file name patterns.")
    return tuple(items)


def layout(files: Collection[str], read: Callable[[str], str]) -> PytestLayout:
    for name in CONFIGS:
        if name not in files:
            continue
        try:
            options = _options(name, read(name))
            if options is not None:
                return PytestLayout(
                    True,
                    _patterns(options.get("python_files", _DEFAULT)),
                    _patterns(options.get("testpaths", ())),
                )
        except (AttributeError, ValueError, TypeError, configparser.Error) as error:
            raise LoopError(f"Could not read pytest collection settings in {name}.") from error
    return PytestLayout()
