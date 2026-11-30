"""Explicit, isolated checks on a trial's WeChat template or iOS Safari preview."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import uuid
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

from .engine import Engine, effective_changes
from .project import LoopError, content_at
from .sandbox import SandboxError, run_probe

WECHAT = Path("/Applications/wechatwebdevtools.app")
NODE = WECHAT / (
    "Contents/Frameworks/nwjs Framework.framework/Helpers/"
    "wechatwebdevtools Helper (Renderer).app/Contents/MacOS/node"
)
COMPILER = WECHAT / "Contents/Resources/package.nw/node_modules/wcc/build/Release/wcc.node"
XCRUN = Path("/usr/bin/xcrun")

_RENDER = """
const fs = require("fs"), vm = require("vm");
const wcc = require(process.cwd() + "/Contents/Resources/package.nw/node_modules/wcc/lib/wcc");
const {source, data, id} = JSON.parse(fs.readFileSync(0, "utf8"));
wcc({files: ["./page.wxml"], contents: [source], cwd: process.cwd()}).then(code => {
  const context = vm.createContext({window: {}, dataJSON: JSON.stringify(data), selectedID: id});
  const inspect = `
    const tree = $gwx("./page.wxml")(JSON.parse(dataJSON));
    const matches = [];
    function collect(node) {
      if (typeof node !== "object" || node === null) return String(node);
      const text = (node.children || []).map(collect).join("");
      if (node.attr && node.attr.id === selectedID) matches.push(text);
      return text;
    }
    collect(tree);
    JSON.stringify({count: matches.length, text: matches.length === 1 ? matches[0] : ""});
  `;
  console.log(vm.runInContext(code + "\\n" + inspect, context, {timeout: 2000}));
}).catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def _simctl(args: list[str], *, timeout: int = 20) -> str:
    result = subprocess.run(
        [str(XCRUN), "simctl", *args], capture_output=True, text=True, timeout=timeout, check=False
    )
    if result.returncode:
        raise LoopError(f"苹果模拟器工具返回错误。{result.stderr.strip()[:400]}")
    return result.stdout.strip()


def _runtimes() -> list[str]:
    if sys.platform != "darwin" or not XCRUN.is_file():
        return []
    rows = json.loads(_simctl(["list", "-j", "runtimes"]))["runtimes"]
    return [
        r["identifier"]
        for r in rows
        if r["isAvailable"]
        and r["identifier"].startswith("com.apple.CoreSimulator.SimRuntime.iOS-")
    ]


def device_status() -> dict[str, object]:
    try:
        runtimes = _runtimes()
        reason = "" if runtimes else "需要 Xcode 中已安装、可用的 iOS 模拟器运行时。"
    except (OSError, ValueError, LoopError, subprocess.SubprocessError) as error:
        runtimes, reason = [], str(error)
    return {
        "ios_simulator": {"runtimes": runtimes, "reason": reason},
        "wechat_template": {
            "compiler_installed": NODE.is_file() and COMPILER.is_file(),
            "scope": "微信开发者工具自带编译器的离线模板渲染",
        },
        "wechat_simulator": {
            "supported": False,
            "reason": "当前适配器支持离线模板，尚未接入独立微信模拟器。",
        },
    }


def _fixture(engine: Engine, name: str, suffix: str) -> str:
    if not name.endswith(suffix):
        raise LoopError(f"请选择试跑工作树中的 {suffix} 文件。")
    with engine.controller():
        state = engine.load()
        engine.ensure_baseline(state)
        if name not in state["tracked"] and name not in effective_changes(state["rounds"]):
            raise LoopError("所选文件不在已核验的试跑版本中。")
        value = content_at(engine.worktree, name)
        if value is None:
            raise LoopError("当前试跑版本中找不到所选文件。")
        return value


def _evidence(
    kind: str, source: str, element: str, expected: str, observed: dict[str, Any]
) -> dict[str, object]:
    if observed.get("count") != 1 or observed.get("text") != expected:
        raise LoopError(
            f"验收失败，元素 {element!r} 的匹配数为 {observed.get('count')}，实际文字为 {str(observed.get('text'))[:320]!r}。"
        )
    return {
        "target": kind,
        "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
        "element": element,
        "actual": expected,
    }


def wechat_template(
    engine: Engine, file: str, element: str, expected: str, data: dict[str, Any]
) -> dict[str, object]:
    source = _fixture(engine, file, ".wxml")
    observation = template_observation(source, element, data, 20)
    return _evidence("wechat-offline-template", source, element, expected, observation)


def template_observation(
    source: str, element: str, data: dict[str, Any], timeout: int
) -> dict[str, Any]:
    if not NODE.is_file() or not COMPILER.is_file():
        raise LoopError("未找到微信开发者工具及其自带的模板编译器。")
    payload = json.dumps({"source": source, "id": element, "data": data}, ensure_ascii=False)
    result = run_probe(WECHAT, (str(NODE), "-e", _RENDER), payload, timeout)
    if result.returncode:
        raise LoopError("微信模板编译或渲染失败。" + result.stderr.strip()[:500])
    observed = json.loads(result.stdout.splitlines()[-1])
    if not isinstance(observed, dict):
        raise LoopError("微信编译器未返回可核对的渲染结果。")
    return observed


class _StaticFragment(HTMLParser):
    """Rebuild inert markup. Never open project URLs or execute project scripts."""

    tags: ClassVar[set[str]] = {
        "article",
        "aside",
        "b",
        "button",
        "div",
        "em",
        "footer",
        "h1",
        "h2",
        "h3",
        "header",
        "label",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "section",
        "small",
        "span",
        "strong",
        "ul",
    }

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.tags or any(k not in {"id", "class"} or v is None for k, v in attrs):
            raise LoopError("预览仅接受静态 HTML 片段、id 和 class。")
        rendered = "".join(
            f' {key}="{html.escape(value or "", quote=True)}"' for key, value in attrs
        )
        self.parts.append(f"<{tag}{rendered}>")

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.tags:
            raise LoopError("预览中含有不支持的 HTML 标签。")
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(html.escape(data))


def ios_preview(
    engine: Engine, file: str, element: str, expected: str, runtime: str, device_type: str
) -> dict[str, object]:
    source = _fixture(engine, file, ".html")
    fragment = _StaticFragment()
    fragment.feed(source)
    fragment.close()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,95}", element):
        raise LoopError("请给出由字母、数字、下划线或短横组成的元素 id。")
    if runtime not in _runtimes():
        raise LoopError("所选 iOS 模拟器运行时未安装或不可用。可用运行时见 devices status。")
    types = json.loads(_simctl(["list", "-j", "devicetypes"]))["devicetypes"]
    if not any(
        t["identifier"] == device_type and t.get("productFamily") == "iPhone" for t in types
    ):
        raise LoopError("请选择 Xcode 已列出的 iPhone 模拟器型号标识。")
    token = secrets.token_urlsafe(30)
    observed: dict[str, Any] = {}
    finished = threading.Event()
    script = f"""const items=document.querySelectorAll('#{element}');
fetch('./{token}/result',{{method:'POST',body:JSON.stringify({{count:items.length,
text:items.length===1?items[0].textContent:''}})}});"""
    document = (
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        + "".join(fragment.parts)
        + f'<script nonce="{token}">{script}</script>'
    ).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_GET(self) -> None:
            if self.path != f"/{token}":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'nonce-{token}'; connect-src 'self'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(document)

        def do_POST(self) -> None:
            if self.path != f"/{token}/result" or finished.is_set():
                self.send_error(404)
                return
            size = self.headers.get("Content-Length", "")
            if not size.isdecimal() or not 0 < int(size) <= 65_536:
                self.send_error(400)
                return
            value = json.loads(self.rfile.read(int(size)))
            if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                self.send_error(400)
                return
            observed.update(value)
            finished.set()
            self.send_response(204)
            self.end_headers()

    with (
        tempfile.TemporaryDirectory(prefix="beaverloop-simulator-") as temp,
        ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
    ):
        args = ["--set", temp]
        identifier = str(
            uuid.UUID(_simctl([*args, "create", "BeaverLoop", device_type, runtime], timeout=120))
        )
        try:
            _simctl([*args, "bootstatus", identifier, "-b"], timeout=300)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                _simctl(
                    [*args, "openurl", identifier, f"http://127.0.0.1:{server.server_port}/{token}"]
                )
                if not finished.wait(45):
                    raise LoopError("模拟器没有回传页面元素，无法确认预览结果。")
            finally:
                server.shutdown()
                thread.join()
            return {
                **_evidence("ios-simulator-safari", source, element, expected, observed),
                "runtime": runtime,
                "device_type": device_type,
            }
        finally:
            # The UUID is returned by create inside this private device set.
            _simctl([*args, "delete", identifier], timeout=120)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="验收独立本地模板或模拟器预览")
    cmds = parser.add_subparsers(dest="command", required=True)
    cmds.add_parser("status")
    for name in ("wechat-template", "ios-preview"):
        cmd = cmds.add_parser(name)
        cmd.add_argument("--state", type=Path, required=True)
        cmd.add_argument("--file", required=True)
        cmd.add_argument("--id", required=True)
        cmd.add_argument("--expect", required=True)
        if name == "wechat-template":
            cmd.add_argument("--data", default="{}")
        else:
            cmd.add_argument("--runtime", required=True)
            cmd.add_argument("--device-type", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            result = device_status()
        elif args.command == "wechat-template":
            data = json.loads(args.data)
            if not isinstance(data, dict):
                raise LoopError("--data 应为 JSON 对象。")
            result = wechat_template(Engine(args.state), args.file, args.id, args.expect, data)
        else:
            result = ios_preview(
                Engine(args.state), args.file, args.id, args.expect, args.runtime, args.device_type
            )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, LoopError, SandboxError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
