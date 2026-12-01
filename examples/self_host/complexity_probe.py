"""Run the frozen maintenance comparison against one snapshot file."""

from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def check(filename: str, before: str, sources: dict[str, str]) -> int:
    with TemporaryDirectory() as scratch:
        trusted = Path(scratch)
        for name, text in sources.items():
            path = trusted / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        (trusted / "src/self_improve/__init__.py").touch()
        original_paths = sys.path.copy()
        sys.path.insert(0, str(trusted / "maintenance"))
        try:
            return compare(filename, before)
        finally:
            sys.path[:] = original_paths


def compare(filename: str, before: str) -> int:
    from audit import MAX_FILE, _parse, delta, function_debt

    try:
        target = Path.cwd() / filename
        if target.resolve(strict=True) != target:
            raise ValueError("The implementation path must remain a regular snapshot file.")
        with target.open("rb") as file:
            source = file.read(MAX_FILE + 1)
        if len(source) > MAX_FILE:
            raise ValueError("The implementation exceeds the scanner's source size limit.")
        old = _parse(filename, before)
        new = _parse(filename, source.decode("utf-8-sig"))
    except (OSError, ValueError, RuntimeError):
        print("UNCONFIRMED Could not read the frozen implementation path.")
        return 77
    if old is None or new is None:
        print("UNCONFIRMED Could not parse both Python versions.")
        return 77
    findings = delta(list(function_debt(filename, old)), list(function_debt(filename, new)), {})
    if findings:
        for item in findings[:6]:
            row = item.report()
            print(f"FAIL {row['path']} {row['symbol']}: {row['detail']}")
        return 1
    print("PASS")
    return 0
