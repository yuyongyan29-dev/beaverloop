"""Run the selected test file with the verifier's pytest, inside a frozen snapshot."""

from __future__ import annotations

import glob
import hashlib
import importlib
import inspect
import json
import linecache
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Callable, Generator
from functools import cache
from pathlib import Path
from types import CodeType, FrameType, ModuleType, TracebackType
from typing import Any
from warnings import WarningMessage


class Observation:
    """Only frames executed by the collected test body can demonstrate behavior."""

    def __init__(self, root: Path, trusted: Path, source: str, qualname: str) -> None:
        self.root = root
        self.trusted = trusted
        self.qualname = qualname
        self.nonproject_files: set[str] = set()
        self.done_files: set[str] = set()
        self.source_filename = str(root / source) if source else ""
        self.relative = cache(self._relative)
        self.sources: set[str] = set()
        self.case_sources: set[str] = set()
        self.calls = 0
        self.lines: set[int] = set()
        self.test_code: CodeType | None = None
        self.entered = False
        # A suspended generator retains its trace function when it resumes.
        self.trace_lines = self._line
        fixtures = importlib.import_module("_pytest.fixtures")
        self.fixture_frame = fixtures.FixtureRequest.getfixturevalue.__code__

    def start(self, test_code: CodeType | None) -> None:
        self.test_code = test_code
        self.entered = False
        self.case_sources.clear()
        # Once a file has been seen in this case, subsequent calls take one set lookup.
        self.done_files = self.nonproject_files.copy()

    def _relative(self, filename: str) -> str:
        if not filename.startswith(str(self.root) + os.sep) or not filename.endswith(".py"):
            return ""
        path = Path(filename).resolve()
        if path.is_relative_to(self.trusted) or not path.is_relative_to(self.root):
            return ""
        return path.relative_to(self.root).as_posix() if path.is_file() else ""

    def inside_test(self, frame: FrameType | None, test_code: CodeType | None) -> bool:
        while frame is not None:
            code = frame.f_code
            if code is test_code:
                return True
            # A lazy import or a fixture requested inside a test still has its own setup.
            if code.co_name == "<module>" or code is self.fixture_frame:
                break
            frame = frame.f_back
        return False

    def _line(self, frame: FrameType, event: str, arg: Any) -> Any:
        if event == "line" and frame.f_lineno > 0:
            self.lines.add(frame.f_lineno)
        return self.trace_lines

    def _record_file(self, frame: FrameType, filename: str) -> None:
        path = self.relative(filename)
        if not path:
            self.nonproject_files.add(filename)
            self.done_files.add(filename)
        elif self.inside_test(frame, self.test_code):
            self.sources.add(path)
            self.case_sources.add(path)
            self.done_files.add(filename)

    def trace(self, frame: FrameType, event: str, arg: Any) -> Any:
        code = frame.f_code
        if code is self.test_code:
            self.entered = True
        filename = code.co_filename
        if filename not in self.done_files:
            self._record_file(frame, filename)
        if (
            filename == self.source_filename
            and code.co_qualname == self.qualname
            and self.inside_test(frame, self.test_code)
        ):
            if frame.f_trace is not self.trace_lines:
                self.calls += 1
            return self.trace_lines
        return None


def _test_code(item: Any) -> CodeType | None:
    code = getattr(getattr(item, "obj", None), "__code__", None)
    return code if isinstance(code, CodeType) else None


def _test_excerpt(tb: TracebackType) -> str:
    code = tb.tb_frame.f_code
    statement = linecache.getline(code.co_filename, tb.tb_lineno).strip()[:210]
    try:
        lines, first = inspect.getsourcelines(code)
    except (OSError, TypeError):
        return statement
    index = tb.tb_lineno - first
    nearby = lines[max(0, index - 7) : index + 3]
    excerpt = "\n".join(line.rstrip() for line in nearby).strip()[:620]
    if statement not in excerpt:
        return excerpt[:400] + "\n...\n" + statement
    return excerpt


def _traceback(exc: BaseException) -> list[TracebackType]:
    trace = []
    tb = exc.__traceback__
    while tb is not None:
        trace.append(tb)
        tb = tb.tb_next
    return trace


_DISPLAY_OPTION = re.compile(
    r"-[qv]+|-r=?[a-zA-Z]+|-s|-l|--(?:quiet|verbose|no-header|no-summary|disable-warnings|"
    r"disable-pytest-warnings|showlocals|full-trace|tb=(?:auto|long|short|line|native|no)|"
    r"color=(?:auto|yes|no)|show-capture=(?:no|stdout|stderr|log|all)|durations=\d+)"
)
_PRESERVE_OPTIONS = {
    "--strict",
    "--strict-config",
    "--strict-markers",
    "--import-mode=importlib",
    "--import-mode=append",
    "--import-mode=prepend",
}


def _root_config(root: Path) -> str:
    # Choosing a single file on the command line must not select a different, nested config.
    read = importlib.import_module("_pytest.config.findpaths").load_config_dict_from_file
    names = (
        "pytest.toml",
        ".pytest.toml",
        "pytest.ini",
        ".pytest.ini",
        "pyproject.toml",
        "tox.ini",
        "setup.cfg",
    )
    for name in names:
        path = root / name
        if path.is_file() and read(path) is not None:
            return str(path)
    pyproject = root / "pyproject.toml"
    return str(pyproject) if pyproject.is_file() else os.devnull


def _project_options(inipath: Path) -> tuple[list[str], str]:
    config = importlib.import_module("_pytest.config.findpaths").load_config_dict_from_file(inipath)
    value = (config or {}).get("addopts", "")
    raw = getattr(value, "value", value)
    options = iter(shlex.split(raw) if isinstance(raw, str) else raw)
    preserved = []
    for option in options:
        tokens = [option]
        if option in {"--tb", "--color", "--show-capture", "--durations", "-r", "--import-mode"}:
            argument = next(options, "")
            tokens.append(argument)
            option += "=" + argument
        if option in _PRESERVE_OPTIONS:
            preserved.extend(tokens)
        elif not _DISPLAY_OPTION.fullmatch(option):
            return [], f"configured pytest addopts requires {option}"
    return preserved, ""


def _in_testpaths(root: Path, target: Path, patterns: list[str]) -> bool:
    if not patterns:
        return True
    return any(
        target.is_relative_to((root / match).resolve())
        for pattern in patterns
        for match in glob.iglob(pattern, root_dir=root, recursive=True)
    )


def _configuration_issue(session: Any, target: Path) -> str:
    config = session.config
    if not _in_testpaths(config.rootpath, target, config.getini("testpaths")):
        return "test is outside configured pytest testpaths"
    matches = importlib.import_module("_pytest.python").path_matches_patterns
    if not matches(target, config.getini("python_files")):
        return "test does not match configured pytest python_files"
    for path in (target, *target.parents):
        if path == config.rootpath:
            break
        hook = session.gethookproxy(path.parent)
        if hook.pytest_ignore_collect(collection_path=path, config=config):
            return "test is excluded by project collection rules"
    return ""


class Evidence:
    def __init__(self, test: str, observation: Observation, pytest: ModuleType) -> None:
        self.test = test
        self.observation = observation
        self.failed_type = pytest.fail.Exception
        self.exit = pytest.exit
        self.unsupported_warnings = (
            pytest.PytestUnknownMarkWarning,
            pytest.PytestUnhandledThreadExceptionWarning,
            pytest.PytestUnraisableExceptionWarning,
        )
        self.xfail_key = importlib.import_module("_pytest.skipping").xfailed_key
        self.items: dict[str, Any] = {}
        self.made: dict[str, list[tuple[str, str]]] = {}
        self.logged: dict[str, list[tuple[str, str]]] = {}
        self.collection_done = False
        self.collection_issue = ""
        self.issue = ""
        self.failures: dict[str, str] = {}
        self.failure_scopes: set[tuple[str, ...]] = set()
        self.external = ""
        self.finished = False
        self.temp = Path(tempfile.gettempdir()).resolve()
        self.excluded_inputs = [observation.trusted]
        if self.temp != observation.root and self.temp.is_relative_to(observation.root):
            self.excluded_inputs.append(self.temp)
        self.checked_files: dict[str, str] = {}
        self.data_inputs: set[str] = set()
        self.fixtures: dict[str, set[str]] = {}
        self.inputs: set[str] = set()

    def _unknown(self, reason: str) -> None:
        if not self.issue:
            self.issue = reason

    def audit(self, event: str, args: tuple[Any, ...]) -> None:
        if event == "open":
            self._record_input(args[0], args[2])
        elif event.startswith("socket.") or event in {
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.posix_spawn",
            "os.spawn",
            "os.fork",
            "os.forkpty",
            "os.kill",
            "os.killpg",
            "os.startfile",
        }:
            self.external = event
            raise PermissionError("Offline tests cannot use services or launch processes")

    def _record_input(self, name: Any, flags: int) -> None:
        if not isinstance(name, (str, bytes)) or flags & os.O_ACCMODE == os.O_WRONLY:
            return
        try:
            filename = os.path.abspath(os.fsdecode(name))
            if filename not in self.checked_files:
                self.checked_files[filename] = self._input_name(filename)
            if relative := self.checked_files[filename]:
                self.inputs.add(relative)
                if relative.endswith(".py") and self._project_read(sys._getframe(2)):
                    self.data_inputs.add(relative)
        except (OSError, RuntimeError, ValueError):
            # A failed open (e.g. a stale symlink) provides no readable input.
            return

    def _input_name(self, filename: str) -> str:
        path = Path(filename).resolve()
        return (
            path.relative_to(self.observation.root).as_posix()
            if self._is_project_input(path)
            else ""
        )

    def _project_read(self, frame: FrameType | None) -> bool:
        # A Python file may be imported as code and separately read as reference text.
        while frame is not None:
            module = frame.f_globals.get("__name__", "").partition(".")[0]
            if module not in {"pathlib", "io", "codecs", "os"}:
                return bool(self.observation.relative(frame.f_code.co_filename))
            frame = frame.f_back
        return False

    def _is_project_input(self, path: Path) -> bool:
        return (
            path.suffix != ".pyc"
            and path.is_relative_to(self.observation.root)
            and not any(path.is_relative_to(folder) for folder in self.excluded_inputs)
            and path.is_file()
        )

    def pytest_fixture_setup(self, fixturedef: Any, request: Any) -> None:
        code = getattr(inspect.unwrap(fixturedef.func), "__code__", None)
        if isinstance(code, CodeType) and (path := self.observation.relative(code.co_filename)):
            self.fixtures.setdefault(path, set()).add(code.co_name)

    def pytest_internalerror(self, excrepr: Any, excinfo: Any) -> None:
        error = excinfo.value
        self._unknown(f"pytest could not finish: {type(error).__name__}: {str(error)[:480]}")

    def pytest_itemcollected(self, item: Any) -> None:
        nodeid = item.nodeid
        if (
            Path(item.path).resolve() != self.observation.root / self.test
            or not nodeid.startswith(self.test + "::")
            or nodeid in self.items
        ):
            self.collection_issue = "duplicate or unexpected collected test"
        self.items[nodeid] = item

    def pytest_sessionstart(self, session: Any) -> None:
        self.collection_issue = _configuration_issue(session, self.observation.root / self.test)
        if self.collection_issue:
            self.exit(self.collection_issue, returncode=4)

    def pytest_cmdline_parse(self) -> Generator[None, Any, Any]:
        try:
            return (yield)
        finally:
            problem = sys.exc_info()[1]
            if problem is not None:
                cause = problem.__cause__ or problem
                self.collection_issue = f"pytest configuration: {type(cause).__name__}: {cause}"

    def pytest_warning_recorded(self, warning_message: WarningMessage, nodeid: str) -> None:
        category = warning_message.category
        if issubclass(category, self.unsupported_warnings):
            parts = str(warning_message.message).split("\n\n", 2)
            detail = parts[1].splitlines()[-1] if len(parts) > 1 else parts[0].split(" - ", 1)[0]
            self._unknown(f"{nodeid or self.test}: {category.__name__}: {detail}")

    def pytest_collectreport(self, report: Any) -> None:
        if not report.passed:
            crash = getattr(report.longrepr, "reprcrash", None)
            diagnostic = getattr(crash, "message", "") or str(report.longrepr)
            detail = diagnostic.strip().splitlines()[-1] if diagnostic.strip() else report.outcome
            self.collection_issue = f"{report.nodeid or self.test}: collection {detail}"

    def pytest_deselected(self, items: list[Any]) -> None:
        if items:
            self.collection_issue = "pytest deselected tests"

    def pytest_collection_finish(self, session: Any) -> None:
        selected = {item.nodeid: item for item in session.items}
        if (
            self.collection_done
            or not selected
            or len(self.items) != len(session.items)
            or not self._same_items(selected)
        ):
            self.collection_issue = self.collection_issue or "empty or incomplete collection"
        self.collection_done = True

    def _same_items(self, selected: dict[str, Any]) -> bool:
        return len(selected) == len(self.items) and all(
            self.items.get(name) is item for name, item in selected.items()
        )

    def pytest_runtest_call(self, item: Any) -> Generator[None, Any, Any]:
        observer = self.observation
        observer.start(_test_code(item))
        tracer = observer.trace
        previous = sys.gettrace()
        sys.settrace(tracer)
        try:
            return (yield)
        finally:
            intact = sys.gettrace() is tracer
            sys.settrace(previous)
            if not intact or not observer.entered:
                self._unknown(f"{item.nodeid}: test body was not fully observed")

    def _is_assertion(self, exc: BaseException, trace: list[TracebackType]) -> bool:
        if isinstance(exc, AssertionError):
            return True
        if type(exc) is not self.failed_type or len(trace) < 2:
            return False
        # pytest internally uses Failed for unsupported async tests and fixture misuse too.
        caller = trace[-2].tb_frame
        return bool(self.observation.relative(caller.f_code.co_filename)) or (
            caller.f_globals.get("__name__") == "_pytest.raises"
        )

    def _location(self, trace: list[TracebackType]) -> str:
        for entry in reversed(trace):
            relative = self.observation.relative(entry.tb_frame.f_code.co_filename)
            if relative:
                return f" at {relative}:{entry.tb_lineno}"
        return ""

    def _failure_message(
        self, exc: BaseException, trace: list[TracebackType], code: CodeType | None, assertion: bool
    ) -> str:
        detail = str(exc)[:2400]
        reason = self.clean(f"{type(exc).__name__}{self._location(trace)} {detail}")[:520]
        case = next((t for t in trace if t.tb_frame.f_code is code), None)
        if assertion and case is not None:
            reason += "\n" + _test_excerpt(case)
        return reason.strip()

    def _record_exception(self, item: Any, call: Any, report: Any) -> None:
        exc = call.excinfo.value
        trace = _traceback(exc)
        code = _test_code(item)
        assertion = self._is_assertion(exc, trace)
        message = self._failure_message(exc, trace, code, assertion)
        if (
            call.when == "call"
            and report.failed
            and assertion
            and trace
            and self.observation.inside_test(trace[-1].tb_frame, code)
        ):
            self.failures[item.nodeid] = message
            self.failure_scopes.add(tuple(sorted(self.observation.case_sources)))
        else:
            self._unknown(f"{item.nodeid}: {call.when} {message}")

    def pytest_runtest_makereport(self, item: Any, call: Any) -> Generator[None, Any, Any]:
        report = yield
        nodeid, phase = item.nodeid, call.when
        self.made.setdefault(nodeid, []).append((phase, report.outcome))
        if report.nodeid != nodeid or report.when != phase or self.items.get(nodeid) is not item:
            self._unknown("unexpected test report")
        else:
            self._assess_report(item, call, report)
        return report

    def _assess_report(self, item: Any, call: Any, report: Any) -> None:
        if report.skipped or hasattr(report, "wasxfail") or item.stash.get(self.xfail_key, None):
            self._unknown(f"{item.nodeid}: skipped or expected failure")
        elif call.excinfo is not None:
            self._record_exception(item, call, report)
        elif not report.passed:
            self._unknown(f"{item.nodeid}: unexpected {call.when} outcome")

    def pytest_runtest_logreport(self, report: Any) -> None:
        self.logged.setdefault(report.nodeid, []).append((report.when, report.outcome))

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        self.finished = session.testscollected == len(self.items)

    def clean(self, message: str) -> str:
        for path in (str(self.observation.root), str(self.temp)):
            for spelling in dict.fromkeys([path, path.removeprefix("/private")]):
                if path == str(self.observation.root):
                    message = message.replace(spelling + "/", "").replace(spelling, ".")
                else:
                    message = re.sub(re.escape(spelling) + r"/[^\s'\"<>]+", "<tmp>", message)
        message = re.sub(r"(?<= at )0x[\da-fA-F]+", "<address>", message)
        message = re.sub(r"\b(in|took) \d+(?:\.\d+)?\s*(s|ms|seconds)\b", r"\1 <time>", message)
        return message.strip()

    def _complete_execution(self) -> bool:
        expected = {name: ["setup", "call", "teardown"] for name in self.items}
        observed = {name: [phase for phase, _ in reports] for name, reports in self.made.items()}
        return (
            self.collection_done
            and self.finished
            and self.logged == self.made
            and observed == expected
        )

    def _outcome(self, exitcode: int) -> tuple[str, str]:
        if self.external:
            return "unknown", f"test attempted an external operation: {self.external}"
        issue = self.collection_issue or self.issue
        if issue:
            return "unknown", issue
        if not self._complete_execution():
            return "unknown", f"incomplete pytest collection or execution (exit {exitcode})"
        if exitcode != int(bool(self.failures)):
            return "unknown", f"unexpected pytest exit status {exitcode}"
        if self.failures:
            failures = sorted(self.failures.items())
            share = max(120, 2800 // len(failures))
            return "fail", "\n".join(f"{key}: {message[:share]}" for key, message in failures)
        return "pass", "all collected tests passed"

    def result(self, exitcode: int) -> dict[str, Any]:
        status, message = self._outcome(exitcode)
        inventory = ""
        if self.collection_done and not self.collection_issue:
            ids = json.dumps(sorted(self.items), ensure_ascii=True, separators=(",", ":"))
            inventory = hashlib.sha256(ids.encode()).hexdigest()
        return {
            "status": status,
            "message": self.clean(message)[:3100],
            "inventory": inventory,
            "count": len(self.items),
            "sources": sorted(self.observation.sources),
            "inputs": sorted(self.inputs),
            "data_inputs": sorted(self.data_inputs),
            "fixtures": {p: sorted(names) for p, names in self.fixtures.items()},
            "failure_scopes": sorted(self.failure_scopes) if status == "fail" else [],
            "calls": self.observation.calls,
            "lines": sorted(self.observation.lines),
        }


def run(args: list[str]) -> dict[str, Any]:
    root = Path.cwd().resolve()
    trusted = Path(__file__).resolve().parent
    runtime = trusted / "runtime.zip"
    sys.path.insert(0, str(runtime))
    for name in ("pytest", "pluggy", "iniconfig", "packaging", "pygments"):
        module = importlib.import_module(name)
        if not str(module.__file__).startswith(str(runtime) + os.sep):
            raise ImportError("pytest runtime unavailable")
    pytest = sys.modules["pytest"]
    if not pytest.__version__.startswith("9.") or len(args) not in {1, 3}:
        raise ValueError("unsupported pytest runtime or arguments")
    test = (root / args[0]).resolve().relative_to(root).as_posix()
    source, qualname = args[1:] if len(args) == 3 else ("", "")
    evidence = Evidence(test, Observation(root, trusted, source, qualname), pytest)
    # Register wrappers with the trusted pluggy marker before loading any project code.
    pytest.hookimpl(wrapper=True, tryfirst=True)(Evidence.pytest_cmdline_parse)
    pytest.hookimpl(tryfirst=True)(Evidence.pytest_fixture_setup)
    pytest.hookimpl(wrapper=True, trylast=True)(Evidence.pytest_runtest_call)
    pytest.hookimpl(wrapper=True, tryfirst=True)(Evidence.pytest_runtest_makereport)
    sys.addaudithook(evidence.audit)
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    os.environ.pop("PYTEST_ADDOPTS", None)
    os.environ.pop("PYTEST_PLUGINS", None)
    sys.path.extend([str(root), str(root / "src")])
    config_path = _root_config(root)
    options, evidence.collection_issue = _project_options(Path(config_path))
    if evidence.collection_issue:
        return evidence.result(4)
    code = pytest.main(
        [
            "-q",
            "-s",
            "-p",
            "no:cacheprovider",
            "-o",
            "addopts=",
            "-c",
            config_path,
            "--color=no",
            "--rootdir",
            str(root),
            "--confcutdir",
            str(root),
            *options,
            "--",
            test,
        ],
        plugins=[evidence],
    )
    return evidence.result(int(code))


def main() -> None:
    # Even unbuffered writes from a test that exits the interpreter cannot reach stdout.
    output = os.dup(1)
    with open(os.devnull, "wb") as quiet:
        os.dup2(quiet.fileno(), 1)
        os.dup2(quiet.fileno(), 2)
    write, close, terminate = os.write, os.close, os._exit
    encode: Callable[..., str] = json.dumps
    result = {}
    try:
        result = run(sys.argv[1:])
    finally:
        error_type = sys.exc_info()[0]
        if error_type is not None:
            result = {
                "status": "unknown",
                "message": f"pytest verification unavailable: {error_type.__name__}",
                "inventory": "",
                "count": 0,
                "sources": [],
                "inputs": [],
                "data_inputs": [],
                "fixtures": {},
                "failure_scopes": [],
                "calls": 0,
                "lines": [],
            }
        data = (encode(result, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
        view = memoryview(data)
        while view:
            view = view[write(output, view) :]
        close(output)
        terminate(0)


if __name__ == "__main__":
    main()
