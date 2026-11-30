"""Observe execution of a specific function under a frozen, offline unittest suite."""

from __future__ import annotations

import json
from pathlib import Path

from .discovery import _PYTHON_RUNNER
from .sandbox import ProbeResult, run_probe

_OBSERVER = """\
import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

source = str((Path.cwd() / sys.argv[2]).resolve())
name, runner = sys.argv[3:]
del sys.argv[2:]
case_run = unittest.TestCase.run.__code__
calls = 0
lines = set()

def trace_line(frame, event, arg):
    if event == "line" and frame.f_lineno > 0:
        lines.add(frame.f_lineno)
    return trace_line

def trace_call(frame, event, arg):
    global calls
    code = frame.f_code
    if code.co_filename != source or code.co_qualname != name:
        return None
    # Calls at test-module import time do not exercise the target in a test case.
    caller = frame.f_back
    while caller is not None:
        if caller.f_code is case_run:
            # A generator or coroutine retains its local trace when it resumes.
            if frame.f_trace is not trace_line:
                calls += 1
            return trace_line
        caller = caller.f_back
    return None

output = io.StringIO()
sys.settrace(trace_call)
try:
    with contextlib.redirect_stdout(output):
        exec(runner, {"__name__": "__main__"})
except SystemExit as exc:
    status = exc.code
finally:
    sys.settrace(None)

if status == 0 and output.getvalue() == "PASS\\n":
    if calls and lines:
        print(json.dumps({"calls": calls, "lines": sorted(lines)}))
    else:
        print("UNCONFIRMED test did not exercise the target function")
        status = 77
else:
    print(output.getvalue(), end="")
sys.exit(status)
"""


def observe_test(
    root: Path, test_path: str, target_path: str, qualname: str, timeout: int
) -> ProbeResult:
    """Return called source lines only when the unchanged suite reports success."""
    argv = ("python3", "-I", "-S", "-B", "-c", _OBSERVER, test_path, target_path, qualname)
    result = run_probe(root, (*argv, _PYTHON_RUNNER), "", timeout)
    if result.returncode == 77 or (result.returncode == 1 and result.stdout.startswith("FAIL ")):
        return result
    if result.returncode == 0:
        # A test can exit the interpreter before the frozen runner has reported.
        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError):
            data = None
        if isinstance(data, dict) and set(data) == {"calls", "lines"}:
            calls, lines = data["calls"], data["lines"]
            if (
                type(calls) is int
                and calls > 0
                and isinstance(lines, list)
                and lines
                and all(type(line) is int and line > 0 for line in lines)
                and lines == sorted(set(lines))
            ):
                return result
    return ProbeResult(77, "UNCONFIRMED incomplete test observation\n", result.stderr)
