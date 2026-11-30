"""Tap a counter in a dedicated, already-authorized loopback WeChat DevTools guest."""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from .engine import Engine
from .project import LoopError, content_at

_APP = Path("/Applications/wechatwebdevtools.app")
_CLI = _APP / "Contents/MacOS/cli"
_FILES = (
    "app.js",
    "app.json",
    "pages/counter/index.js",
    "pages/counter/index.wxml",
    "project.config.json",
)
_FIXTURE_SHA = "04230312fac4fdc1966238c57252c17497126ae45b96d82496deab48f4dd482f"
_DRIVER = """
const [library, port, proof] = process.argv.slice(1);
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
(async () => {
  const program = await require(library).connect({wsEndpoint:'ws://127.0.0.1:'+port});
  try {
    const info = await program.systemInfo();
    if (info.platform !== 'devtools') throw Error('目标不是开发者工具模拟器。');
    const account = await program.callWxMethod('getAccountInfoSync');
    if (account?.miniProgram?.appId !== 'touristappid') throw Error('目标不是游客测试小程序。');
    const page = await program.currentPage();
    if (!page || page.path !== 'pages/counter/index') throw Error('当前页面与本次样板不符。');
    const proofElement = await page.$('#proof');
    if (!proofElement || await proofElement.text() !== proof) throw Error('当前项目不是本次独立样板。');
    const count = await page.$('#count'), button = await page.$('#increment');
    if (!count || !button || await count.text() !== '0') throw Error('样板初始状态不符。');
    await button.tap();
    for (let attempt = 0; attempt < 40; attempt++) {
      if (await count.text() === '1') {
        console.log(JSON.stringify({target:'wechat-devtools-simulator',page:page.path,
          appid:account.miniProgram.appId,before:0,after:1}));
        return;
      }
      await delay(100);
    }
    throw Error('已点击，但页面没有显示计数 1。');
  } finally { program.disconnect(); }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
"""


def _copy_fixture(engine: Engine, relative: str, project: Path, proof: str) -> None:
    with engine.controller():
        state = engine.load()
        engine.ensure_baseline(state)
        sources: dict[str, str] = {}
        digest = hashlib.sha256()
        for filename in _FILES:
            name = (Path(relative) / filename).as_posix()
            if name not in state["tracked"]:
                raise LoopError("样板文件必须来自选定的试跑版本。")
            value = content_at(engine.worktree, name)
            if value is None:
                raise LoopError("所选试跑工作树缺少完整的离线计数样板。")
            digest.update(filename.encode() + b"\0" + value.encode() + b"\0")
            sources[filename] = value
        if digest.hexdigest() != _FIXTURE_SHA:
            raise LoopError("只允许已核对的离线游客计数样板。请使用随项目提供的原始样板。")
    # Never open the checkout or copy private configs, npm modules, or other app code.
    for filename, value in sources.items():
        target = project / filename
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(value.replace("BEAVERLOOP_TEST_INSTANCE", proof), encoding="utf-8")


def _guest_profile(guest_home: Path, port: int) -> Path:
    personal = Path.home().resolve()
    guest = guest_home.resolve()
    if guest == personal or personal.is_relative_to(guest) or not guest.is_dir():
        raise LoopError("请选择单独初始化的测试用户目录。")
    candidates = []
    for status in (guest / "Library/Application Support/微信开发者工具").glob(
        "*/Default/.ide-status"
    ):
        resolved = status.resolve()
        if not resolved.is_relative_to(guest) or resolved.is_relative_to(personal / "Library"):
            continue
        declared = status.with_name(".ide")
        if (
            declared.is_file()
            and declared.resolve().is_relative_to(guest)
            and status.read_text().strip() == "On"
            and declared.read_text().strip() == str(port)
        ):
            candidates.append(status.parent.parent.resolve())
    if len(candidates) != 1:
        raise LoopError("独立测试客体尚未在指定端口开启开发者工具服务。请指定已经授权的独立实例。")
    return candidates[0]


def _owns_listener(port: int, profile: Path) -> bool:
    # Both the IDE port and the automation port must be local-only and owned by the
    # selected DevTools profile. Never attach just because something answers a port.
    if not 1 <= port <= 65535:
        return False
    result = subprocess.run(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpnt"],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    if result.returncode:
        return False
    pids = {int(s[1:]) for s in result.stdout.splitlines() if s.startswith("p")}
    listeners = {s[1:] for s in result.stdout.splitlines() if s.startswith("n")}
    if not listeners or not pids or not listeners <= {f"127.0.0.1:{port}", f"[::1]:{port}"}:
        return False
    for pid in pids:
        for _ in range(8):
            line = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "ppid=,command="],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            ).stdout.strip()
            if not line:
                return False
            parent, cmd = line.split(maxsplit=1)
            if not cmd.startswith(str(_APP / "Contents") + "/"):
                return False
            if f" --user-data-dir={profile} " in f" {cmd} ":
                break
            pid = int(parent)
        else:
            return False
    return True


def _local_process(
    cmd: list[str], guest: Path, project: Path, ports: list[int], timeout: int
) -> str:
    # The child gets no personal proxy/credentials/settings; the sandbox only permits
    # outgoing sockets to the selected localhost ports. The CLI may receive local IDE IPC.
    ports_allowed = " ".join(f'(remote ip "localhost:{port}")' for port in ports)
    if cmd[0] == str(_CLI):
        # The official CLI negotiates a second local IPC socket with its IDE.
        ports_allowed = '(remote ip "localhost:*")'
    policy = (
        f"(version 1)(allow default)(deny network-outbound)(allow network-outbound {ports_allowed})"
        '(deny process-exec (literal "/usr/bin/open"))'
        '(deny file-write*)(allow file-write* (subpath (param "GUEST")) '
        '(subpath (param "SCRATCH")) (literal "/dev/null"))'
        '(deny file-read* (subpath (param "PERSONAL_WECHAT")) (subpath (param "KEYCHAINS")))'
    )
    personal = Path.home().resolve() / "Library"
    proc = subprocess.run(
        [
            "/usr/bin/sandbox-exec",
            "-D",
            f"GUEST={guest.resolve()}",
            "-D",
            f"SCRATCH={project.parent.resolve()}",
            "-D",
            f"PERSONAL_WECHAT={personal / 'Application Support/微信开发者工具'}",
            "-D",
            f"KEYCHAINS={personal / 'Keychains'}",
            "-p",
            policy,
            *cmd,
        ],
        cwd=project,
        env={
            "HOME": str(guest),
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "TMPDIR": str(project.parent),
            "LC_ALL": "C",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode:
        raise LoopError("微信测试实例调用失败。" + (proc.stderr or proc.stdout).strip()[-600:])
    return proc.stdout


def check_counter(
    engine: Engine, fixture: str, guest_home: Path, ide_port: int, automator: Path
) -> dict[str, Any]:
    if sys.platform != "darwin" or not _CLI.is_file():
        raise LoopError("此适配器需要 macOS 版微信开发者工具。")
    if not 1 <= ide_port <= 65535:
        raise LoopError("请选择有效的本地测试服务端口。")
    guest = guest_home.resolve()
    profile = _guest_profile(guest, ide_port)
    if not _owns_listener(ide_port, profile):
        raise LoopError("服务端口未绑定到指定测试客体的本地回环地址。")
    library = automator.resolve()
    package = library / "package.json"
    if (
        not package.is_file()
        or json.loads(package.read_text()).get("name") != "miniprogram-automator"
    ):
        raise LoopError("请提供单独安装的官方 miniprogram-automator 模块目录。")
    if library.is_relative_to(engine.directory) or library.is_relative_to(
        Path(engine.load()["repo"])
    ):
        raise LoopError("请使用试跑和源项目之外安装的自动化客户端。")
    node = shutil.which("node")
    if not node:
        raise LoopError("缺少 Node.js，无法运行官方自动化客户端。")
    with tempfile.TemporaryDirectory(prefix="beaverloop-wechat-project-") as temp:
        project = Path(temp) / "counter"
        proof = secrets.token_hex(24)
        _copy_fixture(engine, fixture, project, proof)
        with socket.socket() as available:
            available.bind(("127.0.0.1", 0))
            port = available.getsockname()[1]
        cli_args = ["--project", str(project), "--port", str(ide_port)]
        try:
            _local_process(
                [str(_CLI), "auto", *cli_args, "--auto-port", str(port)],
                guest,
                project,
                [ide_port, port],
                45,
            )
            for _ in range(20):
                if _owns_listener(port, profile):
                    break
                time.sleep(0.2)
            else:
                raise LoopError("独立模拟器没有在指定回环端口进入自动化状态。")
            result = _local_process(
                [node, "-e", _DRIVER, str(library), str(port), proof], guest, project, [port], 25
            )
            return dict(json.loads(result.strip().splitlines()[-1]))
        finally:
            if _owns_listener(ide_port, profile):
                _local_process(
                    [str(_CLI), "close", *cli_args], guest, project, [ide_port, port], 15
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在独立的游客小程序模拟器中点击计数并读回结果")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--guest-home", type=Path, required=True)
    parser.add_argument("--ide-port", type=int, required=True)
    parser.add_argument("--automator", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(
            json.dumps(
                check_counter(
                    Engine(args.state), args.fixture, args.guest_home, args.ide_port, args.automator
                ),
                ensure_ascii=False,
            )
        )
        return 0
    except (OSError, ValueError, LoopError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
