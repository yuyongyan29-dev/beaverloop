import argparse
import json
import re
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def hold_requests(pending):
    def hold(route):
        pending.append(route)

    return hold


p = argparse.ArgumentParser()
p.add_argument("repo", type=Path)
p.add_argument("source", type=Path)
p.add_argument("round", type=int, choices=(1, 2))
p.add_argument("--small", action="store_true")
args = p.parse_args()
helpers = runpy.run_path(str(Path(__file__).resolve().parents[1] / "agent_town_motion/replay.py"))
records = []
with sync_playwright() as api, api.chromium.launch(args=["--enable-unsafe-swiftshader"]) as browser:
    for width, preference in (
        [(1280, "no-preference")] if args.small else [(390, "reduce"), (1280, "no-preference")]
    ):
        with helpers["empty_town"](args.repo) as url:
            page = browser.new_page(
                viewport={"width": width, "height": 800}, reduced_motion=preference
            )
            page.set_default_timeout(12000)
            errors = []
            page.on("pageerror", lambda error, target=errors: target.append(str(error)))
            page.route("**/api/weather", lambda r: r.fulfill(json={}))
            page.route(
                "**/js/main.js",
                lambda r: r.fulfill(
                    body=args.source.read_text(), content_type="text/javascript; charset=utf-8"
                ),
            )
            page.goto(url, wait_until="domcontentloaded")
            button = page.locator('button[data-act="replay"]')
            expect(button).to_have_text("回放")
            path = "**/api/events?*"
            page.route(
                path, lambda r: r.fulfill(status=503, json={"error": "controlled local check"})
            )
            button.focus()
            page.keyboard.press("Enter")
            error = page.locator('.toast[style*="#d64541"]').first
            expect(error).to_be_visible()
            failure_title = error.locator("b").inner_text()
            failure_body = error.locator("span").inner_text()
            assert failure_title != "没有可回放的事件" and failure_title
            expect(button).to_be_enabled()
            expect(button).not_to_have_class(re.compile(r"\bon\b"))
            page.unroute(path)
            if args.round == 2:
                pending = []
                page.route(path, hold_requests(pending))
                page.keyboard.press("Enter")
                page.wait_for_function("() => document.querySelector('[data-act=replay]') !== null")
                page.keyboard.press("Enter")
                page.wait_for_timeout(180)
                assert len(pending) == 1, len(pending)
                pending[0].continue_()
                page.unroute(path)
            else:
                page.keyboard.press("Enter")
            expect(
                page.locator(".toast b").filter(has_text=re.compile("^没有可回放的事件$"))
            ).to_be_visible()
            for event in (
                {"kind": "turnStart"},
                {"kind": "toolStart", "tool": "shell", "toolId": "prooftool"},
            ):
                receipt = page.request.post(
                    url + "/api/ingest",
                    data={
                        "agent": "codex",
                        "events": [
                            {
                                "sid": "replay-design-check",
                                "cwd": "/demo",
                                "prompt": "试跑",
                                **event,
                            }
                        ],
                    },
                )
                assert receipt.ok, receipt.text()
            page.keyboard.press("Enter")
            expect(button).to_have_class(re.compile(r"\bon\b"))
            expect(page.locator("#replay")).to_be_visible()
            page.keyboard.press("Enter")
            expect(button).not_to_have_class(re.compile(r"\bon\b"))
            assert errors == [], errors
            records.append(
                {
                    "width": width,
                    "motion": preference,
                    "failure_title": failure_title,
                    "failure_body": failure_body,
                    "empty": True,
                    "keyboard_recovery": True,
                    "dedup": args.round == 2,
                }
            )
            page.close()
print(json.dumps(records, ensure_ascii=False))
