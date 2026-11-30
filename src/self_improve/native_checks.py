"""Project platform checks run against the same frozen snapshots as command checks."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .project import LoopError, content_at, safe_path
from .sandbox import ProbeResult, SandboxError


def _template_fields(raw: dict[str, Any]) -> set[str]:
    file = raw.get("file")
    if (
        not isinstance(raw.get("data"), dict)
        or not isinstance(file, str)
        or not file.endswith(".wxml")
    ):
        raise LoopError("Supply a .wxml template and a JSON data object.")
    if "expect_absent" not in raw:
        return {"file", "id", "expect", "data"}
    if raw["expect_absent"] is not True or "expect" in raw:
        raise LoopError("Use exactly one of expect or expect_absent: true.")
    return {"file", "id", "expect_absent", "data"}


def platform_contract(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LoopError("Expected a platform check definition.")
    kind = raw.get("kind")
    if kind == "python-structure":
        from .structure import validate_structure

        return validate_structure(raw)
    fields = {"extension-popup": {"directory", "expect"}}
    if kind == "wechat-template":
        fields[kind] = _template_fields(raw)
    if not isinstance(kind, str) or kind not in fields or set(raw) != {"kind"} | fields[kind]:
        raise LoopError(
            "Use a static extension-popup or wechat-template check with its required fields."
        )
    if not all(
        isinstance(raw[k], str) and raw[k].strip() for k in fields[kind] - {"data", "expect_absent"}
    ):
        raise LoopError(
            "Platform check paths, element IDs and expected text must be nonempty strings."
        )
    return raw


def check_platform(root: Path, spec: dict[str, Any], timeout: int) -> ProbeResult:
    try:
        if spec["kind"] == "python-structure":
            from .structure import verify_structure

            return verify_structure(root, spec, timeout)
        if spec["kind"] == "extension-popup":
            from .extension import _copy_popup, _read_popup, testing_browser

            browser = testing_browser()
            if browser is None:
                raise LoopError("Install Playwright Chromium or Chrome for Testing.")
            directory = spec["directory"]
            resources = root if directory == "." else safe_path(root, directory)
            names = {
                file.relative_to(root).as_posix() for file in resources.iterdir() if file.is_file()
            }
            with tempfile.TemporaryDirectory(prefix="beaverloop-popup-") as folder:
                profile = Path(folder).resolve()
                extension = profile / "extension"
                extension.mkdir()
                popup = _copy_popup(root, names, directory, extension)
                proof = _read_popup(browser, profile, extension, popup, spec["expect"], timeout)
            healthy, actual = bool(proof["passed"]), proof["text"]
        else:
            from .devices import template_matches, template_observation

            source = content_at(root, spec["file"])
            if source is None:
                raise LoopError("The configured template is absent from the frozen snapshot.")
            data = template_observation(source, spec["id"], spec["data"], timeout)
            expected = None if spec.get("expect_absent") is True else spec["expect"]
            healthy = template_matches(data, expected)
            actual = data
        if healthy:
            return ProbeResult(0, "PASS\n", "")
        return ProbeResult(
            1, "FAIL " + json.dumps(actual, ensure_ascii=False, sort_keys=True)[:1600] + "\n", ""
        )
    except (OSError, LoopError, SandboxError, ValueError) as error:
        return ProbeResult(77, "", str(error)[:600])
