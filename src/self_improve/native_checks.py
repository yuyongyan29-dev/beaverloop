"""Project platform checks run against the same frozen snapshots as command checks."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .project import LoopError, content_at, safe_path
from .sandbox import ProbeResult, SandboxError


def _python_contract(raw: dict[str, Any]) -> dict[str, Any]:
    if raw["kind"] == "pytest":
        from .pytest_checks import validate_pytest

        return validate_pytest(raw)
    from .structure import validate_structure

    return validate_structure(raw)


def _check_python(root: Path, spec: dict[str, Any], timeout: int) -> ProbeResult:
    if spec["kind"] == "pytest":
        from .pytest_checks import verify_pytest

        return verify_pytest(root, spec, timeout)
    from .structure import verify_structure

    return verify_structure(root, spec, timeout)


def platform_contract(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LoopError("Expected a platform check definition.")
    kind = raw.get("kind")
    if kind in ("python-structure", "pytest"):
        return _python_contract(raw)
    fields = {
        "extension-popup": {"directory", "expect"},
        "wechat-template": {"file", "id", "expect", "data"},
    }
    if not isinstance(kind, str) or kind not in fields or set(raw) != {"kind"} | fields[kind]:
        raise LoopError(
            "Use a static extension-popup or wechat-template check with its required fields."
        )
    if not all(isinstance(raw[k], str) and raw[k].strip() for k in fields[kind] - {"data"}):
        raise LoopError(
            "Platform check paths, element IDs and expected text must be nonempty strings."
        )
    if kind == "wechat-template" and (
        not isinstance(raw["data"], dict) or not raw["file"].endswith(".wxml")
    ):
        raise LoopError("Supply a .wxml template and a JSON data object.")
    return raw


def check_platform(root: Path, spec: dict[str, Any], timeout: int) -> ProbeResult:
    try:
        if spec["kind"] in ("python-structure", "pytest"):
            return _check_python(root, spec, timeout)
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
            from .devices import template_observation

            source = content_at(root, spec["file"])
            if source is None:
                raise LoopError("The configured template is absent from the frozen snapshot.")
            data = template_observation(source, spec["id"], spec["data"], timeout)
            healthy = data.get("count") == 1 and data.get("text") == spec["expect"]
            actual = data
        if healthy:
            return ProbeResult(0, "PASS\n", "")
        return ProbeResult(
            1, "FAIL " + json.dumps(actual, ensure_ascii=False, sort_keys=True)[:1600] + "\n", ""
        )
    except (OSError, LoopError, SandboxError, ValueError) as error:
        return ProbeResult(77, "", str(error)[:600])
