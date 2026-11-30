import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from self_improve.devices import COMPILER, NODE, main, template_matches, template_observation
from self_improve.native_checks import check_platform, platform_contract
from self_improve.project import LoopError
from self_improve.sandbox import ProbeResult

TEMPLATE = {"kind": "wechat-template", "file": "page.wxml", "id": "message", "data": {}}


class TemplateExpectationTests(unittest.TestCase):
    def test_config_requires_exactly_one_expectation(self):
        for expectation in ({"expect": "消息"}, {"expect_absent": True}):
            spec = TEMPLATE | expectation
            self.assertEqual(platform_contract(spec), spec)
        for expectation in (
            {},
            {"expect": None},
            {"expect": " "},
            {"expect": "消息", "expect_absent": True},
            {"expect_absent": False},
            {"expect_absent": 1},
            {"expect_absent": "true"},
            {"expect_absent": None},
            {"expect_absent": True, "extra": True},
        ):
            with self.subTest(expectation=expectation), self.assertRaises(LoopError):
                platform_contract(TEMPLATE | expectation)
        with self.assertRaises(LoopError):
            platform_contract({"kind": "extension-popup", "directory": ".", "expect_absent": True})

    def test_match_requires_reliable_count_and_text(self):
        for observed in (
            {},
            {"text": ""},
            {"count": 0},
            {"count": False, "text": ""},
            {"count": 0.0, "text": ""},
            {"count": "0", "text": ""},
            {"count": 0, "text": "损坏"},
            {"count": 1, "text": ""},
            {"count": 2, "text": ""},
        ):
            with self.subTest(observed=observed):
                self.assertFalse(template_matches(observed, None))
        self.assertTrue(template_matches({"count": 0, "text": ""}, None))
        self.assertTrue(template_matches({"count": 1, "text": ""}, ""))
        self.assertFalse(template_matches({"count": True, "text": "消息"}, "消息"))
        self.assertFalse(template_matches({"count": 2, "text": "消息"}, "消息"))

    def test_frozen_platform_check_exits_for_pass_failure_and_missing_render(self):
        cases = (
            ({"expect_absent": True}, {"count": 0, "text": ""}, 0),
            ({"expect_absent": True}, {"count": 1, "text": ""}, 1),
            ({"expect_absent": True}, {"count": 2, "text": ""}, 1),
            ({"expect": "消息"}, {"count": 1, "text": "消息"}, 0),
            ({"expect": "消息"}, {"count": 1, "text": "其他"}, 1),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            absent = TEMPLATE | {"expect_absent": True}
            self.assertEqual(check_platform(root, absent, 5).returncode, 77)
            source = root / "page.wxml"
            source.write_text("   ", encoding="utf-8")
            self.assertEqual(check_platform(root, absent, 5).returncode, 77)
            source.write_text('<view id="message"/>', encoding="utf-8")
            for expectation, observation, code in cases:
                with (
                    self.subTest(expectation=expectation, observation=observation),
                    patch("self_improve.devices.template_observation", return_value=observation),
                ):
                    result = check_platform(root, platform_contract(TEMPLATE | expectation), 5)
                    self.assertEqual(result.returncode, code)
                    if code == 0:
                        self.assertEqual(result.stdout, "PASS\n")

    def test_damaged_compiler_output_is_inconclusive(self):
        with (
            patch("self_improve.devices.NODE") as node,
            patch("self_improve.devices.COMPILER") as compiler,
            patch("self_improve.devices.run_probe") as probe,
        ):
            node.is_file.return_value = compiler.is_file.return_value = True
            for output in ("", "wcc diagnostic\n", "null", "[]", "{}", '{"count":false,"text":""}'):
                probe.return_value = ProbeResult(0, output, "")
                with self.subTest(output=output), self.assertRaisesRegex(LoopError, "渲染结果"):
                    template_observation("<view/>", "message", {}, 5)

    def test_single_template_cli_accepts_one_expectation_and_ios_still_needs_text(self):
        args = ["--state", "unused", "--file", "page.wxml", "--id", "message"]
        for options, observed, actual in (
            (["--absent"], {"count": 0, "text": ""}, None),
            (["--expect", "消息"], {"count": 1, "text": "消息"}, "消息"),
        ):
            with (
                patch("self_improve.devices._fixture", return_value="<view/>"),
                patch("self_improve.devices.template_observation", return_value=observed),
                redirect_stdout(io.StringIO()) as output,
            ):
                self.assertEqual(main(["wechat-template", *args, *options]), 0)
                proof = json.loads(output.getvalue())
                self.assertEqual(proof["actual"], actual)
                if actual is None:
                    self.assertEqual(proof["count"], 0)
        for command in (
            ["wechat-template", *args],
            ["wechat-template", *args, "--expect", "消息", "--absent"],
            ["ios-preview", *args, "--runtime", "ios", "--device-type", "iphone", "--absent"],
        ):
            with (
                self.subTest(command=command),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as error,
            ):
                main(command)
            self.assertEqual(error.exception.code, 2)

    @unittest.skipUnless(
        sys.platform == "darwin" and NODE.is_file() and COMPILER.is_file(),
        "requires the installed WeChat DevTools native compiler",
    )
    def test_real_renderer_distinguishes_conditional_removal_from_hidden_or_broken_nodes(self):
        cases = (
            ('<view wx:if="{{shown}}" id="message"/>', {}, 0),
            ('<view wx:if="{{shown}}" id="message"/>', {"shown": True}, 1),
            ('<view style="display:none" id="message"/>', {}, 1),
            ('<view hidden="{{true}}" id="message"/>', {}, 1),
            ('<view wx:for="{{rows}}" id="message"/>', {"rows": [1, 2]}, 2),
        )
        for source, data, count in cases:
            with self.subTest(source=source, data=data):
                observation = template_observation(source, "message", data, 15)
                self.assertEqual(observation["count"], count)
                self.assertEqual(template_matches(observation, None), count == 0)
        for source in ("<view>", '<include src="missing.wxml"/>'):
            with self.subTest(source=source), self.assertRaisesRegex(LoopError, "编译或渲染失败"):
                template_observation(source, "message", {}, 15)
