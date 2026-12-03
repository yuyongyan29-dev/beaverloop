"""Read a static, permission-free extension popup in a fresh Chromium test profile."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import select
import signal
import subprocess
import tempfile
import time
from html import escape
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any

from .engine import Engine, effective_changes
from .local_budget import (
    LOW_PRIORITY,
    LocalAdmissionError,
    LocalBudget,
    LocalBudgetError,
    local_budget,
)
from .project import LoopError, content_at, safe_path

_TAGS = {
    "html",
    "head",
    "title",
    "body",
    "main",
    "section",
    "article",
    "header",
    "footer",
    "nav",
    "h1",
    "h2",
    "h3",
    "p",
    "div",
    "span",
    "strong",
    "em",
    "small",
    "ul",
    "ol",
    "li",
    "br",
}
_CSS_PROPERTIES = {
    "color",
    "background-color",
    "font-family",
    "font-size",
    "font-weight",
    "text-align",
    "line-height",
    "margin",
    "padding",
    "border",
    "border-radius",
}
_CSP = "default-src 'none'; script-src 'none'; object-src 'none'; style-src 'self'; connect-src 'none'; base-uri 'none'; form-action 'none'"
_FIXTURE_TEXT = "The extension popup is ready."
_FIXTURE_HTML = f"<!doctype html><html><head><title>BeaverLoop</title></head><body><main>{_FIXTURE_TEXT}</main></body></html>"


class _Popup(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.html: list[str] = []
        self.sheets: set[str] = set()
        self.stack: list[str] = []

    def handle_decl(self, decl: str) -> None:
        if decl.casefold() != "doctype html":
            raise LoopError("Only an HTML doctype is supported.")
        self.html.append("<!doctype html>")

    def unknown_decl(self, data: str) -> None:
        raise LoopError("Unsupported popup declaration.")

    def handle_pi(self, data: str) -> None:
        raise LoopError("Unsupported popup processing instruction.")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if len(fields) != len(attrs):
            raise LoopError("Duplicate popup attributes are unsupported.")
        if tag == "meta" and fields == {"charset": "utf-8"}:
            self.html.append('<meta charset="utf-8">')
            return
        if tag == "link":
            path = fields.get("href") or ""
            if (
                set(fields) != {"rel", "href"}
                or fields["rel"] != "stylesheet"
                or not re.fullmatch(r"[A-Za-z0-9_-]+\.css", path)
            ):
                raise LoopError("Only local, same-directory stylesheets are supported.")
            self.sheets.add(path)
            if len(self.sheets) > 4:
                raise LoopError("At most four stylesheets can be verified.")
            self.html.append(f'<link rel="stylesheet" href="{path}">')
            return
        if tag not in _TAGS:
            raise LoopError(f"Unsupported popup element: {tag}")
        rendered = []
        for name, value in attrs:
            if (
                name not in {"lang", "class", "id"}
                or value is None
                or not re.fullmatch(r"[A-Za-z0-9 _-]{1,128}", value)
            ):
                raise LoopError(f"Unsupported popup attribute: {name}")
            rendered.append(f' {name}="{escape(value, quote=True)}"')
        self.html.append(f"<{tag}{''.join(rendered)}>")
        if tag != "br":
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in {"br", "link", "meta"}:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        self.html.append(escape(data))

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack.pop() != tag:
            raise LoopError("Close the popup's static HTML elements in order.")
        self.html.append(f"</{tag}>")


def _stylesheet(source: str) -> str:
    """Serialize simple declarations, excluding functions, escapes, imports and URL-bearing rules."""
    rules = []
    rest = source.strip()
    while rest:
        rule = re.match(r"([.#]?[A-Za-z][A-Za-z0-9_-]*)\s*\{([^{}]*)\}", rest)
        if not rule:
            raise LoopError("Use simple class, ID or tag selectors in a static stylesheet.")
        declarations = []
        for item in rule[2].split(";"):
            if not item.strip():
                continue
            name, _, value = (word.strip() for word in item.partition(":"))
            if name not in _CSS_PROPERTIES or not re.fullmatch(r"[A-Za-z0-9#.,% -]{1,90}", value):
                raise LoopError(f"Unsupported static stylesheet declaration: {name}")
            declarations.append(f"{name}: {value};")
        rules.append(rule[1] + " {" + " ".join(declarations) + "}")
        rest = rest[rule.end() :].strip()
    return "\n".join(rules)


def _copy_popup(root: Path, names: set[str], directory: str, target: Path) -> str:
    if directory != ".":
        safe_path(root, directory)
    prefix = "" if directory == "." else directory + "/"

    def read(name: str) -> str:
        path = prefix + name
        if path not in names:
            raise LoopError(f"Include the popup resource in the approved trial: {path}")
        data = content_at(root, path)
        if data is None:
            raise LoopError(f"Missing popup resource: {path}")
        return data

    manifest = json.loads(read("manifest.json"))
    keys = {
        "manifest_version",
        "name",
        "description",
        "version",
        "action",
        "permissions",
        "host_permissions",
    }
    if (
        not isinstance(manifest, dict)
        or set(manifest) - keys
        or manifest.get("manifest_version") != 3
    ):
        raise LoopError(
            "Choose a static Manifest V3 popup without background code or additional capabilities."
        )
    if any(manifest.get(key, []) != [] for key in ("permissions", "host_permissions")):
        raise LoopError("The static popup adapter requires empty extension and host permissions.")
    name, version, action = manifest.get("name"), manifest.get("version"), manifest.get("action")
    if (
        not isinstance(name, str)
        or not name.strip()
        or not isinstance(version, str)
        or not re.fullmatch(r"\d+(\.\d+){0,3}", version)
    ):
        raise LoopError("Configure an extension name and numeric version.")
    if not isinstance(action, dict) or set(action) - {"default_popup", "default_title"}:
        raise LoopError("Configure a static default_popup in the extension action.")
    popup = action.get("default_popup")
    if not isinstance(popup, str) or not re.fullmatch(
        r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.html", popup
    ):
        raise LoopError("The popup must be a local relative HTML resource.")
    parsed = _Popup()
    parsed.feed(read(popup))
    parsed.close()
    if parsed.stack:
        raise LoopError("Close all static popup elements.")
    page = safe_path(target, popup)
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("".join(parsed.html), encoding="utf-8")
    for sheet in parsed.sheets:
        local = (PurePosixPath(popup).parent / sheet).as_posix()
        (page.parent / sheet).write_text(_stylesheet(read(local)), encoding="utf-8")
    (target / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 3,
                "version": version,
                "name": name,
                "action": {"default_popup": popup},
                "content_security_policy": {"extension_pages": _CSP},
            }
        ),
        encoding="utf-8",
    )
    return popup


def testing_browser() -> Path | None:
    """Use Playwright's full Chromium or Chrome for Testing, never an installed personal browser."""
    for cache in (
        Path.home() / "Library/Caches/ms-playwright",
        Path.home() / ".cache/ms-playwright",
    ):
        builds = [p for p in cache.glob("chromium-*") if p.name[9:].isdigit()]
        for build in sorted(builds, key=lambda p: int(p.name[9:]), reverse=True):
            for pattern in (
                "chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
                "chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
                "chrome-linux*/chrome",
            ):
                for candidate in build.glob(pattern):
                    if candidate.is_file() and os.access(candidate, os.X_OK):
                        return candidate
    return None


class _BrowserPipe:
    """Small synchronous CDP client over anonymous pipes; no listening debugging port."""

    def __init__(self, process: subprocess.Popen[bytes], deadline: float, budget: LocalBudget) -> None:
        self.process = process
        self.deadline = deadline
        self.budget = budget
        self.buffer = bytearray()
        self.sequence = 0

    def call(self, method: str, params: dict[str, object], session: str = "") -> dict[str, Any]:
        writer, reader = self.process.stdin, self.process.stdout
        assert writer is not None and reader is not None
        self.sequence += 1
        message: dict[str, object] = {"id": self.sequence, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        writer.write(json.dumps(message).encode() + b"\x00")
        writer.flush()
        while time.monotonic() < self.deadline:
            self.budget.check()
            end = self.buffer.find(0)
            if end >= 0:
                reply = json.loads(self.buffer[:end])
                del self.buffer[: end + 1]
                if reply.get("id") != self.sequence:
                    continue
                if "error" in reply:
                    raise LoopError(f"Browser could not complete {method}: {reply['error']}")
                result: dict[str, Any] = reply["result"]
                return result
            delay = min(1, max(0, self.deadline - time.monotonic()))
            if not select.select([reader], [], [], delay)[0]:
                continue
            data = os.read(reader.fileno(), 8192)
            if not data:
                raise LoopError(
                    "The isolated Chromium process exited before the popup was verified."
                )
            self.buffer.extend(data)
            if len(self.buffer) > 1_000_000:
                raise LoopError("The isolated browser response exceeded the expected size.")
        raise LoopError("The static extension check timed out.")


def _read_popup(
    browser: Path, root: Path, extension: Path, popup: str, expected: str, timeout: int = 15
) -> dict[str, object]:
    # Chromium maps the absolute path of a keyless unpacked extension to a 32-letter ID.
    extension_id = (
        hashlib.sha256(os.fsencode(extension))
        .hexdigest()[:32]
        .translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
    )
    url = f"chrome-extension://{extension_id}/{popup}"
    command = [
        "/bin/sh",
        "-c",
        'exec 3<&0 4>&1; exec "$@" </dev/null >/dev/null',
        "browser",
        str(browser),
        "--headless=new",
        "--remote-debugging-pipe",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-default-apps",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-component-update",
        "--disable-crashpad-for-testing",
        "--disable-gpu",
        "--no-pings",
        "--disable-quic",
        "--use-mock-keychain",
        "--password-store=basic",
        "--proxy-server=http://offline.invalid:1",
        "--proxy-bypass-list=<-loopback>",
        "--host-resolver-rules=MAP * ~NOTFOUND",
        f"--load-extension={extension}",
        f"--disable-extensions-except={extension}",
        f"--user-data-dir={root / 'profile'}",
        "about:blank",
    ]
    with local_budget(root) as budget, subprocess.Popen(
        [*LOW_PRIORITY, *command],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "TMPDIR": str(root),
            "XDG_CONFIG_HOME": str(root / "config"),
            "XDG_CACHE_HOME": str(root / "cache"),
        },
    ) as process:
        deadline = time.monotonic() + timeout
        pipe = _BrowserPipe(process, deadline, budget)
        try:
            version = pipe.call("Browser.getVersion", {})["product"]
            target = pipe.call("Target.createTarget", {"url": "about:blank"})["targetId"]
            session = pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})[
                "sessionId"
            ]
            navigation = pipe.call("Page.navigate", {"url": url}, session)
            if "errorText" in navigation:
                raise LoopError(f"Unable to load the isolated popup: {navigation['errorText']}")
            expression = "({url: location.href, state: document.readyState, extensionId: globalThis.chrome?.runtime?.id, title: document.title, text: document.body?.innerText})"
            while time.monotonic() < deadline:
                budget.check()
                response = pipe.call(
                    "Runtime.evaluate", {"expression": expression, "returnByValue": True}, session
                )
                dom = response["result"].get("value", {})
                if (
                    dom.get("url") == url
                    and dom.get("extensionId") == extension_id
                    and dom.get("state") == "complete"
                ):
                    budget.check()
                    return {
                        "passed": expected in dom.get("text", ""),
                        "browser": version,
                        "url": dom["url"],
                        "title": dom["title"],
                        "text": dom.get("text", ""),
                    }
                time.sleep(0.04)
            raise LoopError("The extension popup did not finish loading.")
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def extension_smoke(state_directory: Path, directory: str, expected_text: str) -> dict[str, object]:
    if not expected_text.strip():
        raise LoopError("Specify nonempty text expected in the rendered popup.")
    engine = Engine(state_directory)
    browser = testing_browser()
    if browser is None:
        raise LoopError(
            "A full Playwright Chromium or Chrome for Testing installation is required."
        )
    with tempfile.TemporaryDirectory(prefix="beaverloop-extension-") as temporary:
        root = Path(temporary).resolve()
        extension = root / "extension"
        extension.mkdir()
        with engine.controller():
            state = engine.load()
            if state["pending_write"]:
                raise LoopError("Resume the pending trial update before measuring the extension.")
            engine.ensure_baseline(state)
            names = set(state["tracked"]) | set(effective_changes(state["rounds"]))
            popup = _copy_popup(engine.worktree, names, directory, extension)
        return _read_popup(browser, root, extension, popup, expected_text)


def extension_status() -> dict[str, object]:
    browser = testing_browser()
    if browser is None:
        return {
            "ready": False,
            "testing_browser_detected": False,
            "requires": "A full Playwright Chromium or Chrome for Testing installation.",
        }
    try:
        with tempfile.TemporaryDirectory(prefix="beaverloop-extension-") as temporary:
            root = Path(temporary).resolve()
            source, destination = root / "sample", root / "extension"
            source.mkdir()
            destination.mkdir()
            (source / "manifest.json").write_text(
                json.dumps(
                    {
                        "manifest_version": 3,
                        "name": "BeaverLoop",
                        "version": "1",
                        "action": {"default_popup": "popup.html"},
                    }
                ),
                encoding="utf-8",
            )
            (source / "popup.html").write_text(_FIXTURE_HTML, encoding="utf-8")
            popup = _copy_popup(source, {"manifest.json", "popup.html"}, ".", destination)
            proof = _read_popup(browser, root, destination, popup, _FIXTURE_TEXT)
        return {"ready": proof["passed"], "adapter": "static-popup", "smoke": proof}
    except (LoopError, LocalAdmissionError, LocalBudgetError, OSError, ValueError) as error:
        return {"ready": False, "testing_browser_detected": True, "requires": str(error)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    parser.add_argument(
        "--directory", default=".", help="Extension directory relative to the trial."
    )
    parser.add_argument("--expect", help="Text expected in the rendered popup body.")
    args = parser.parse_args()
    if args.state is None and (args.expect is not None or args.directory != "."):
        parser.error("Supply --state and --expect when verifying a project popup.")
    if args.state is not None and not args.expect:
        parser.error("Supply --expect for the specified trial.")
    try:
        report = (
            extension_status()
            if args.state is None
            else extension_smoke(args.state, args.directory, args.expect)
        )
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report.get("passed", report.get("ready", False)) else 1
    except (LoopError, LocalAdmissionError, LocalBudgetError, OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
