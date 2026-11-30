"""Run a native desktop acceptance check in isolated, fresh processes on macOS."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

from .engine import Engine, effective_changes
from .project import LoopError, safe_path, snapshot
from .sandbox import SandboxError, run_probe

# A real native window and checkbox, kept offscreen so the fixture never takes focus.
APPKIT_SAMPLE = """ObjC.import("AppKit")
function run() {
    const app = $.NSApplication.sharedApplication
    app.setActivationPolicy($.NSApplicationActivationPolicyProhibited)
    const frame = $.NSMakeRect(0, 0, 240, 100)
    const window = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(
        frame, $.NSWindowStyleMaskTitled, $.NSBackingStoreBuffered, false)
    window.title = "BeaverLoop Desktop"
    const box = $.NSButton.alloc.initWithFrame($.NSMakeRect(10, 10, 200, 30))
    box.setButtonType($.NSButtonTypeSwitch)
    window.contentView.addSubview(box)
    const before = box.state
    box.performClick(null)
    return ObjC.unwrap(window.title) + ": " + before + " -> " + box.state
}
"""
SAMPLE_ARGV = ("osascript", "-l", "JavaScript", "app.js")
SAMPLE_EXPECTED = "BeaverLoop Desktop: 0 -> 1\n"


def _measure(
    root: Path, argv: tuple[str, ...], stdin: str, expected: str, timeout: float, samples: int
) -> dict[str, object]:
    if not 1 <= samples <= 5:
        raise LoopError("Choose between one and five fresh processes.")
    timings = []
    observations = []
    passed = True
    for _ in range(samples):
        started = time.monotonic_ns()
        result = run_probe(root, argv, stdin, timeout)
        timings.append(round((time.monotonic_ns() - started) / 1_000_000, 2))
        observations.append(
            {
                "exit": result.returncode,
                "stdout": result.stdout[:3500],
                "stderr": result.stderr[:3500],
            }
        )
        passed = result.returncode == 0 and result.stdout == expected
        if not passed:
            break
    return {
        "passed": passed,
        "probe_elapsed_ms": timings,
        "median_probe_elapsed_ms": statistics.median(timings),
        "observations": observations,
    }


def desktop_smoke(state_directory: Path, check_id: str, samples: int = 3) -> dict[str, object]:
    """Measure an already configured native app or AppKit JavaScript entry in the trial snapshot."""
    engine = Engine(state_directory)
    with ExitStack() as scope:
        with engine.controller():
            state = engine.load()
            if state["pending_write"]:
                raise LoopError("Resume the pending trial update before measuring the desktop app.")
            engine.ensure_baseline(state)
            settings = state["settings"]
            check = next((item for item in settings["checks"] if item["id"] == check_id), None)
            if check is None:
                raise LoopError(
                    "Select a desktop check already present in this trial's configuration."
                )
            argv = tuple(check["argv"])
            if (
                argv[:3]
                in {("osascript", "-l", "JavaScript"), ("/usr/bin/osascript", "-l", "JavaScript")}
                and len(argv) >= 4
            ):
                entry = argv[3]
            else:
                entry = argv[0].removeprefix("./")
                path = PurePosixPath(entry)
                if (
                    len(path.parts) < 4
                    or path.parts[-3:-1] != ("Contents", "MacOS")
                    or not path.parts[-4].endswith(".app")
                ):
                    raise LoopError(
                        "Configure an AppKit JavaScript entry or a local .app/Contents/MacOS executable."
                    )
            names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
            if entry not in names or not safe_path(engine.worktree, entry).is_file():
                raise LoopError("The desktop entry must be a file in the approved trial snapshot.")
            root = scope.enter_context(snapshot(engine.worktree, names))
        result = _measure(
            root, argv, check["stdin"], check["stdout"], settings["check_timeout"], samples
        )
    return {"check": check_id, "base": state["base"], **result}


def _testing_browser() -> bool:
    caches = [Path.home() / "Library/Caches/ms-playwright", Path.home() / ".cache/ms-playwright"]
    return any(
        path.is_file() and os.access(path, os.X_OK)
        for cache in caches
        for pattern in (
            "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
            "chromium-*/chrome-linux*/chrome",
        )
        for path in cache.glob(pattern)
    )


def platform_status() -> dict[str, object]:
    """Report verified adapter readiness and the local tools detected for remaining platforms."""
    desktop: dict[str, object] = {"ready": False, "adapter": "macos-appkit-process"}
    if sys.platform == "darwin":
        try:
            with tempfile.TemporaryDirectory(prefix="beaverloop-desktop-") as tmp:
                root = Path(tmp).resolve()
                (root / "app.js").write_text(APPKIT_SAMPLE, encoding="utf-8")
                proof = _measure(root, SAMPLE_ARGV, "", SAMPLE_EXPECTED, 10, 1)
            desktop.update(ready=proof["passed"], smoke=proof)
            if not proof["passed"]:
                desktop["requires"] = "The offscreen native checkbox check must pass."
        except (OSError, SandboxError) as error:
            desktop["requires"] = str(error)
    else:
        desktop["requires"] = "macOS AppKit and the supported read-only verification sandbox."
    xcode = Path("/Applications/Xcode.app/Contents/Developer/usr/bin/simctl")
    wechat = Path("/Applications/wechatwebdevtools.app/Contents/MacOS/cli")
    return {
        "desktop": desktop,
        "browser_extension": {
            "ready": False,
            "testing_browser_detected": _testing_browser(),
            "requires": "An offline extension renderer verified with an isolated profile.",
        },
        "wechat_devtools": {
            "ready": False,
            "cli_detected": wechat.is_file() and os.access(wechat, os.X_OK),
            "requires": "An isolated test project and a verified development-tool automation session.",
        },
        "mobile_simulator": {
            "ready": False,
            "ios_simctl_detected": xcode.is_file(),
            "android_emulator_detected": shutil.which("emulator") is not None,
            "requires": "A dedicated simulator and a verified test-app launch and interaction.",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, help="An existing isolated trial.")
    parser.add_argument("--check", help="Configured desktop acceptance check ID.")
    parser.add_argument("--samples", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    if (args.state is None) != (args.check is None):
        parser.error("Supply --state and --check together.")
    try:
        if args.state is None:
            print(json.dumps(platform_status(), indent=2))
            return 0
        report = desktop_smoke(args.state, args.check, args.samples)
        print(json.dumps(report, indent=2))
        return 0 if report["passed"] else 1
    except (LoopError, SandboxError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
