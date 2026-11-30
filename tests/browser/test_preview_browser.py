"""Check the installed package's offline file in Chromium and WebKit."""

import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from self_improve.preview import comparison


def snapshot(title):
    return f"""<!doctype html><meta name="viewport" content="width=device-width">
        <style>
          #desktop {{ display: none }}
          @media (min-width: 901px) {{ #desktop {{ display: block }} }}
          @media (prefers-color-scheme: dark) {{ body {{ color: rgb(240, 230, 220) }} }}
          summary {{ transition: color .2s }}
          @media (prefers-reduced-motion: reduce) {{ summary {{ transition: none }} }}
        </style><h1>{title}</h1><aside id="desktop">桌面导航</aside>
        <details><summary>查看记录</summary>已展开</details>"""


def paper_pixel(page, x=0, y=0):
    return page.screenshot(clip={"x": int(x) + 1, "y": int(y) + 2, "width": 1, "height": 1})


class OfflinePreviewBrowserTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.api = self.enterContext(sync_playwright())
        original, proposal = snapshot("原记录"), snapshot("候选记录")
        (self.root / "original.html").write_text(original, encoding="utf-8")
        self.review = self.root / "review.html"
        self.review.write_text(comparison(original, proposal), encoding="utf-8")

    def check_snapshot(self, page, width, scheme):
        page.set_viewport_size({"width": width, "height": 800})
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        page.goto((self.root / "original.html").as_uri())
        direct_color = page.locator("body").evaluate("(node) => getComputedStyle(node).color")
        direct_desktop = page.locator("#desktop").is_visible()
        paper = paper_pixel(page)
        page.goto(self.review.as_uri())
        for version, heading in (("本轮方案", "候选记录"), ("改动前", "原记录")):
            page.get_by_role("radio", name=version).check()
            frame = page.locator("iframe:visible")
            expect(frame).to_have_count(1)
            expect(frame).to_have_attribute("sandbox", "")
            position = frame.bounding_box()
            self.assertEqual(position["width"], width)
            document = frame.content_frame
            expect(document.locator("h1")).to_have_text(heading)
            self.assertEqual(document.locator("#desktop").is_visible(), direct_desktop)
            expect(document.locator("body")).to_have_css("color", direct_color)
            expect(document.locator("summary")).to_have_css("transition-duration", "0s")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), width)
        page.get_by_role("radio").nth(2).check()
        for frame in page.locator("iframe:visible").all():
            position = frame.bounding_box()
            self.assertEqual(paper_pixel(page, position["x"], position["y"]), paper)

    def check_keyboard_and_layout(self, page):
        page.set_viewport_size({"width": 1280, "height": 800})
        page.goto(self.review.as_uri())
        after = page.get_by_role("radio", name="本轮方案")
        expect(after).to_be_checked()
        page.keyboard.press("Tab")
        expect(after).to_be_focused()
        page.keyboard.press("Tab")
        proposal = page.frame_locator('iframe[title="本轮方案"]')
        expect(proposal.locator("summary")).to_be_focused()
        page.keyboard.press("Enter")
        expect(proposal.locator("details")).to_have_attribute("open", "")
        page.keyboard.press("Shift+Tab")
        expect(after).to_be_focused()
        page.keyboard.press("ArrowLeft")
        expect(page.get_by_role("radio", name="改动前")).to_be_checked()
        original = page.frame_locator('iframe[title="改动前"]')
        expect(original.locator("details")).not_to_have_attribute("open", "")
        page.keyboard.press("ArrowRight")
        expect(proposal.locator("details")).to_have_attribute("open", "")
        page.keyboard.press("ArrowRight")
        expect(page.get_by_role("radio", name="并排对照（各占半宽）")).to_be_checked()
        frames = page.locator("iframe:visible")
        expect(frames).to_have_count(2)
        left, right = (item.bounding_box() for item in frames.all())
        self.assertGreaterEqual(right["x"], left["x"] + left["width"])
        self.assertEqual(left["y"], right["y"])
        page.set_viewport_size({"width": 320, "height": 640})
        expect(page.get_by_role("radio", name="上下对照")).to_be_checked()
        left, right = (item.bounding_box() for item in frames.all())
        self.assertEqual((left["width"], right["width"]), (320, 320))
        self.assertGreaterEqual(right["y"], left["y"] + left["height"])
        expect(proposal.locator("details")).to_have_attribute("open", "")

    def check_short_window_with_large_text(self, page):
        page.set_viewport_size({"width": 320, "height": 256})
        page.emulate_media(forced_colors="active")
        page.goto(self.review.as_uri())
        page.locator("html").evaluate("(node) => { node.style.fontSize = '200%'; }")
        candidate = page.get_by_role("radio", name="本轮方案")
        page.keyboard.press("Tab")
        expect(candidate).to_be_focused()
        expect(page.locator("label:focus-within")).to_have_css("outline-style", "solid")
        page.keyboard.press("ArrowRight")
        expect(page.get_by_role("radio", name="上下对照")).to_be_checked()
        for title in ("改动前", "本轮方案"):
            frame = page.locator(f'iframe[title="{title}"]')
            self.assertGreaterEqual(frame.bounding_box()["height"], 160)
            summary = frame.content_frame.locator("summary")
            page.keyboard.press("Tab")
            expect(summary).to_be_focused()
            page.keyboard.press("Enter")
            expect(frame.content_frame.locator("details")).to_have_attribute("open", "")
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth"), 320)
        self.assertGreater(page.evaluate("document.documentElement.scrollHeight"), 256)

    def exercise(self, browser):
        self.addCleanup(browser.close)
        context = browser.new_context(offline=True)
        page = context.new_page()
        for width in (320, 390, 900, 901, 1280):
            for scheme in ("light", "dark"):
                with self.subTest(width=width, scheme=scheme):
                    self.check_snapshot(page, width, scheme)
        self.check_keyboard_and_layout(context.new_page())
        self.check_short_window_with_large_text(context.new_page())

    def test_chromium(self):
        self.exercise(self.api.chromium.launch())

    def test_webkit(self):
        self.exercise(self.api.webkit.launch())
