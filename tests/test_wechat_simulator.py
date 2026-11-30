import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from self_improve.engine import Engine
from self_improve.project import LoopError, git
from self_improve.wechat_simulator import (
    _APP,
    _DRIVER,
    _FILES,
    _copy_fixture,
    _guest_profile,
    _local_process,
    _owns_listener,
)

ROOT = Path(__file__).resolve().parents[1]
WS = _APP / "Contents/Resources/package.nw/js/libs/vseditor/extensions/node_modules/ws"
LIBRARY = Path(os.environ.get("BEAVERLOOP_AUTOMATOR", "/missing"))
NODE = shutil.which("node")

# Test peer for the public miniprogram-automator client. It does not launch an IDE.
_PEER = """
const [ws,proof,mode] = process.argv.slice(1);
const server = new (require(ws).Server)({host:'127.0.0.1',port:0});
server.on('listening',() => console.log(server.address().port));
server.on('connection',sock => {
  let count = 0;
  sock.on('message',raw=>{
    const {id,method,params} = JSON.parse(raw);
    let result;
    if (method==='Tool.getInfo') result={SDKVersion:'3.13.0'};
    else if (method==='App.callWxMethod' && params.method==='getSystemInfoSync')
      result={result:{platform:mode==='phone'?'ios':'devtools'}};
    else if (method==='App.callWxMethod' && params.method==='getAccountInfoSync')
      result={result:{miniProgram:{appId:mode==='appid'?'different':'touristappid'}}};
    else if (method==='App.getCurrentPage') result={pageId:'one',path:'pages/counter/index',query:{}};
    else if (method==='Page.getElement') result={elementId:params.selector,tagName:'view'};
    else if (method==='Element.getDOMProperties')
      result={properties:[params.elementId==='#proof'?(mode==='wrong'?'other':proof):String(count)]};
    else if (method==='Element.tap' && params.elementId==='#increment') {
      console.log('TAP'); count++; result={};
    } else {sock.send(JSON.stringify({id,error:{message:'unexpected method '+method}}));return;}
    sock.send(JSON.stringify({id,result}));
  });
  sock.on('close',()=>server.close());
});
"""


class WechatSimulatorTests(unittest.TestCase):
    def test_guest_port_requires_an_independent_initialized_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            guest = Path(temp).resolve()
            profile = guest / "Library/Application Support/微信开发者工具/test-profile"
            default = profile / "Default"
            default.mkdir(parents=True)
            (default / ".ide").write_text("12345")
            for state in ("Off", "On"):
                (default / ".ide-status").write_text(state)
                if state == "Off":
                    with self.assertRaises(LoopError):
                        _guest_profile(guest, 12345)
                else:
                    self.assertEqual(_guest_profile(guest, 12345), profile)
                    with self.assertRaises(LoopError):
                        _guest_profile(guest, 12346)
        with self.assertRaises(LoopError):
            _guest_profile(Path.home(), 12345)

    def test_only_dedicated_loopback_listener_can_be_selected(self):
        profile = Path("/tmp/guest profile")

        def command(cmd, **kwargs):
            if "/usr/sbin/lsof" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=self.listeners)
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=f"1 {_APP}/Contents/MacOS/wechatwebdevtools --user-data-dir={self.owner}",
            )

        with patch("self_improve.wechat_simulator.subprocess.run", side_effect=command):
            for endpoint, owner, wanted in (
                ("127.0.0.1:1234", profile, True),
                ("*:1234", profile, False),
                ("127.0.0.1:1234", Path("/tmp/other"), False),
            ):
                self.listeners = f"p12\nn{endpoint}\n"
                self.owner = owner
                self.assertIs(_owns_listener(1234, profile), wanted)

    def test_snapshot_omits_unrelated_project_code_and_refuses_modified_fixture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            repo = root / "repo"
            shutil.copytree(ROOT / "examples/wechat_simulator", repo / "fixture")
            (repo / "fixture/private.config.json").write_text('{"fixture":"unrelated"}')
            git(repo, "init", "-q")
            git(repo, "add", ".")
            git(
                repo,
                "-c",
                "user.name=Trial",
                "-c",
                "user.email=trial@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-qm",
                "fixture",
            )
            e = Engine(root / "trial")
            e.initialize(repo, ROOT / "examples/report/config.json", "HEAD")
            target = root / "copy"
            _copy_fixture(e, "fixture", target, "unique-marker")
            self.assertEqual(
                sorted(str(f.relative_to(target)) for f in target.rglob("*") if f.is_file()),
                list(_FILES),
            )
            self.assertIn("unique-marker", (target / "pages/counter/index.wxml").read_text())
            self.assertEqual(
                json.loads((target / "project.config.json").read_text())["appid"], "touristappid"
            )
            (e.worktree / "fixture/app.js").write_text("App({different:true})")
            with self.assertRaises(LoopError):
                _copy_fixture(e, "fixture", root / "changed", "x")

    @unittest.skipUnless(
        NODE and (WS / "package.json").is_file() and (LIBRARY / "package.json").is_file(),
        "set BEAVERLOOP_AUTOMATOR to an independent miniprogram-automator installation",
    )
    def test_official_client_replays_identity_checks_tap_and_counter_readback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for mode in ("ok", "wrong", "phone", "appid"):
                with (
                    self.subTest(mode=mode),
                    subprocess.Popen(
                        [NODE, "-e", _PEER, str(WS), "nonce", mode],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                    ) as peer,
                ):
                    try:
                        port = int(peer.stdout.readline())
                        cmd = [NODE, "-e", _DRIVER, str(LIBRARY), str(port), "nonce"]
                        if mode == "ok":
                            data = json.loads(_local_process(cmd, root, root, [port], 8))
                            self.assertEqual((data["before"], data["after"]), (0, 1))
                        else:
                            with self.assertRaises(LoopError):
                                _local_process(cmd, root, root, [port], 8)
                        output, _ = peer.communicate(timeout=3)
                        self.assertEqual(output.strip(), "TAP" if mode == "ok" else "")
                    finally:
                        if peer.poll() is None:
                            peer.terminate()
