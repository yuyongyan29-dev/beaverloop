import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from self_improve.devices import (
    COMPILER,
    NODE,
    _simctl,
    _StaticFragment,
    ios_preview,
    wechat_template,
)
from self_improve.engine import Engine
from self_improve.local_budget import LocalBudgetError
from self_improve.project import LoopError, git

ROOT = Path(__file__).resolve().parents[1]
DEVICE = "com.apple.CoreSimulator.SimDeviceType.iPhone-example"
RUNTIME = "com.apple.CoreSimulator.SimRuntime.iOS-example"
UUID = "95dfbc13-edd6-43ee-8022-f219544d1031"
GIB = 1024**3


class DeviceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        project = root / "project"
        shutil.copytree(ROOT / "examples/devices", project)
        git(project, "init", "-q")
        git(project, "add", ".")
        git(
            project,
            "-c",
            "user.name=Trial",
            "-c",
            "user.email=trial@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "preview fixture",
        )
        self.engine = Engine(root / "trial")
        self.engine.initialize(project, ROOT / "examples/report/config.json", "HEAD")

    @unittest.skipUnless(
        sys.platform == "darwin" and NODE.is_file() and COMPILER.is_file(),
        "requires the installed WeChat DevTools native compiler",
    )
    def test_real_offline_wechat_compiler_renders_data_and_refuses_bad_assertion(self):
        def verify(count, text):
            return wechat_template(self.engine, "summary.wxml", "result", text, {"count": count})

        self.assertEqual(verify(2, "已选 2 件")["target"], "wechat-offline-template")
        self.assertEqual(verify(0, "尚未选择")["actual"], "尚未选择")
        with self.assertRaisesRegex(LoopError, "实际文字"):
            verify(1, "已选 2 件")

    @unittest.skipUnless(os.environ.get("BEAVERLOOP_IOS_SMOKE") == "1", "opt-in simulator boot")
    def test_actual_isolated_simulator_reads_the_reviewed_fragment(self):
        rows = json.loads(
            subprocess.check_output(["xcrun", "simctl", "list", "devices", "available", "-j"])
        )
        pairs = [
            (runtime, device["deviceTypeIdentifier"])
            for runtime, devices in rows["devices"].items()
            if ".iOS-" in runtime
            for device in devices
            if device["name"].startswith("iPhone") and device["isAvailable"]
        ]
        self.assertTrue(
            pairs, "Install an iOS Simulator runtime with an available iPhone device type."
        )
        runtime, device = pairs[-1]

        def simulate_missing_install_reply(args, *, timeout=20, budget=None):
            result = _simctl(args, timeout=timeout, budget=budget)
            if args[0] == "--set" and args[2] == "install":
                # Keep the real install and render while exercising recovery from a lost reply.
                raise subprocess.TimeoutExpired(args, timeout)
            return result

        with patch("self_improve.devices._simctl", side_effect=simulate_missing_install_reply):
            result = ios_preview(self.engine, "summary.html", "result", "已选 2 件", runtime, device)
        self.assertIs(result["install_command_timed_out"], True)
        self.assertEqual(result["actual"], "已选 2 件")

    def test_untracked_or_manual_inputs_never_reach_the_device(self):
        (self.engine.worktree / "outside.html").write_text("<p>altered</p>")
        with patch("self_improve.devices._simctl") as tool, self.assertRaises(LoopError):
            ios_preview(self.engine, "outside.html", "result", "wrong", RUNTIME, DEVICE)
        tool.assert_not_called()

    def test_html_cannot_load_other_pages_scripts_or_resources(self):
        for fragment in (
            "<script>alert(1)</script>",
            '<img src="https://example.invalid/x">',
            '<p onclick="go()">text</p>',
            '<meta http-equiv="refresh">',
            '<base href="https://example.invalid">',
            '<form action="/submit">',
        ):
            with self.subTest(fragment=fragment), self.assertRaises(LoopError):
                _StaticFragment().feed(fragment)

    def test_bridge_protocol_uses_its_private_device_and_app_receipt(self):
        evidence = self._bridge_receipt()
        self.assertEqual(evidence["actual"], "已选 2 件")
        self.assertNotIn("install_command_timed_out", evidence)

    def test_install_timeout_can_be_verified_by_a_fresh_private_render(self):
        evidence = self._bridge_receipt(install_times_out=True)
        self.assertEqual(evidence["actual"], "已选 2 件")
        self.assertIs(evidence["install_command_timed_out"], True)

    def test_install_timeout_without_a_fresh_render_still_fails(self):
        with self.assertRaisesRegex(LoopError, "安装命令超时.*未启动测试应用"):
            self._bridge_receipt(install_times_out=True, write_fresh_receipt=False)

    def test_simulator_stops_on_growth_limit_or_free_space_floor(self):
        for initial, drop, message in (
            (20 * GIB, 4 * GIB, "limit: 4 GiB"),
            (6 * GIB, 2 * GIB, "at least 5 GiB"),
        ):
            with (
                self.subTest(initial=initial, drop=drop),
                self.assertRaisesRegex(LocalBudgetError, message),
            ):
                self._bridge_receipt(initial_free=initial, free_drop=drop)

    def _bridge_receipt(
        self, *, install_times_out=False, write_fresh_receipt=True, initial_free=20 * GIB, free_drop=2 * GIB
    ):
        commands = []
        data = self.engine.directory / "container"
        disk = SimpleNamespace(free=initial_free)

        def write_receipt(command, **kwargs):
            path = Path(command[command.index("--set") + 1]) / UUID / "data/Containers/Data/Application/app/Documents"
            path.mkdir(parents=True)
            (path / "beaverloop-old.json").write_text('{"count":1,"text":"stale"}')
            self.assertEqual(command[-2], "-BeaverLoopReceipt")
            disk.free = initial_free - free_drop
            if write_fresh_receipt:
                (path / f"beaverloop-{command[-1]}.json").write_text(
                    json.dumps({"count": 1, "text": "已选 2 件"})
                )
            return process

        def tool(args, **options):
            commands.append(args)
            if args == ["list", "-j", "devicetypes"]:
                return json.dumps(
                    {"devicetypes": [{"identifier": DEVICE, "productFamily": "iPhone"}]}
                )
            self.assertEqual(args[0], "--set")
            if args[2] == "create":
                return UUID
            self.assertEqual(args[3], UUID)
            if args[2] == "install" and install_times_out:
                raise subprocess.TimeoutExpired(["xcrun", "simctl", *args], options["timeout"])
            return ""

        with (
            patch("self_improve.devices._runtimes", return_value=[RUNTIME]),
            patch("self_improve.devices._simctl", side_effect=tool),
            patch("self_improve.devices.Popen") as launcher,
            patch("self_improve.local_budget.shutil.disk_usage", return_value=disk),
            patch("self_improve.devices.build_preview_app", return_value=data / "Preview.app"),
        ):
            process = launcher.return_value
            process.__enter__.return_value.poll.return_value = None if write_fresh_receipt else 1
            launcher.side_effect = write_receipt
            try:
                evidence = ios_preview(
                    self.engine, "summary.html", "result", "已选 2 件", RUNTIME, DEVICE
                )
            finally:
                self.assertEqual(
                    [args[2] for args in commands[1:]], ["create", "bootstatus", "install", "delete"]
                )
                self.assertEqual(len({args[1] for args in commands[1:]}), 1)
                if launcher.called:
                    command = launcher.call_args.args[0]
                    self.assertEqual(command[:3], ["/usr/bin/nice", "-n", "10"])
                    start = command.index("--set")
                    self.assertEqual(command[start:start + 4], ["--set", commands[1][1], "launch", UUID])
                if write_fresh_receipt:
                    process.__enter__.return_value.kill.assert_called_once()
                else:
                    process.__enter__.return_value.kill.assert_not_called()
        return evidence

    def test_cancelled_creation_cleans_only_the_fresh_private_device_set(self):
        commands = []

        def tool(args, **options):
            if args == ["list", "-j", "devicetypes"]:
                return json.dumps({"devicetypes": [{"identifier": DEVICE, "productFamily": "iPhone"}]})
            commands.append((args, options))
            if args[2] == "create":
                self.assertIsNotNone(options.get("budget"))
                raise LocalBudgetError("Local work was cancelled.")
            return ""

        with (
            patch("self_improve.devices._runtimes", return_value=[RUNTIME]),
            patch("self_improve.devices._simctl", side_effect=tool),
            patch("self_improve.devices.build_preview_app"),
            self.assertRaisesRegex(LocalBudgetError, "cancelled"),
        ):
            ios_preview(self.engine, "summary.html", "result", "已选 2 件", RUNTIME, DEVICE)
        (create, _), (cleanup, options) = commands
        self.assertEqual(cleanup, [*create[:2], "delete", "all"])
        self.assertNotIn("budget", options)

    def test_missing_runtime_does_not_fall_back_to_a_personal_device(self):
        with (
            patch("self_improve.devices._runtimes", return_value=[]),
            patch("self_improve.devices._simctl") as tool,
            self.assertRaisesRegex(LoopError, "运行时未安装"),
        ):
            ios_preview(self.engine, "summary.html", "result", "已选 2 件", RUNTIME, DEVICE)
        tool.assert_not_called()
