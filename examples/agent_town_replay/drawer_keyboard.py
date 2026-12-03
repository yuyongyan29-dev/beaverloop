"""Check focus on the real Agent Town page before and after each drawer repair."""

import argparse
import json
import runpy
import subprocess
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

MOTION = Path(__file__).resolve().parents[1] / "agent_town_motion" / "replay.py"
PAGE_TIMEOUT_MS = 30_000


def asset(body: bytes):
    def serve(route):
        route.fulfill(body=body, content_type="text/javascript; charset=utf-8")

    return serve


def observe(page, url: str, sources: Path, stage: str) -> dict[str, bool | int]:
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/api/weather", lambda route: route.fulfill(json={}))
    for module in ("hud", "main"):
        contents = (sources / "public" / "js" / f"{module}.js").read_bytes()
        page.route(f"**/js/{module}.js", asset(contents))
    page.goto(url, wait_until="domcontentloaded")
    launcher = page.locator('button[data-act="report"]')
    dispatch = page.locator('button[data-act="dispatch"]')
    drawer = page.locator("#drawer")
    report = page.locator('#tabs button[data-tab="report"]')
    expect(launcher).to_have_text("报表")
    expect(drawer).to_be_hidden()
    count = page.locator("#toolbar button").count()

    launcher.focus()
    page.keyboard.press("Enter")
    expect(drawer).to_be_visible()
    expect(report).to_have_class("on")
    expect(page.locator("#drawer-body")).to_contain_text("近 7 天")
    expect(page.locator("#drawer-body")).to_contain_text("近 30 天")
    entered = report.evaluate("(node) => document.activeElement === node")
    assert entered == (stage != "original"), "Opening the report did not set the expected focus."
    if entered:
        page.keyboard.press("Tab")
        expect(page.locator('#tabs button[data-tab="schedule"]')).to_be_focused()
    else:
        report.focus()
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    returned = launcher.evaluate("(node) => document.activeElement === node")
    assert returned == (stage in {"reviewed", "rejected"}), "Unexpected focus on close."

    dispatch.focus()
    page.keyboard.press("Escape")
    expect(drawer).to_be_hidden()
    preserved = dispatch.evaluate("(node) => document.activeElement === node")
    assert preserved == (stage != "rejected"), "Unexpected focus change on idle Escape."
    expect(page.locator("#toolbar button")).to_have_count(count)
    assert not errors, errors
    return {"opened_focus": entered, "restored_focus": returned, "idle_focus": preserved,
            "toolbar_buttons": count}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("town", type=Path, help="Pinned Agent Town checkout with dependencies")
    parser.add_argument("source", type=Path, help="Agent Town checkout with the desired patch")
    parser.add_argument("stage", choices=("original", "first", "reviewed", "rejected"))
    args = parser.parse_args()
    expect.set_options(timeout=PAGE_TIMEOUT_MS)
    helpers = runpy.run_path(str(MOTION))
    for checkout in (args.town, args.source):
        actual = subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True)
        if actual.strip() != helpers["REVISION"]:
            parser.error("Use the documented Agent Town revision.")

    results = []
    with (
        helpers["empty_town"](args.town) as url,
        sync_playwright() as api,
        api.chromium.launch(args=["--enable-unsafe-swiftshader"]) as browser,
    ):
        for width, motion in ((390, "reduce"), (1280, "no-preference")):
            page = browser.new_page(viewport={"width": width, "height": 800}, reduced_motion=motion)
            page.set_default_timeout(PAGE_TIMEOUT_MS)
            try:
                results.append({"width": width, "motion": motion,
                                **observe(page, url, args.source, args.stage)})
            finally:
                page.close()
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
