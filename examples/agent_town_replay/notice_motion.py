"""Check the notification behavior of the exported Agent Town frontend rounds."""

import argparse
import json
import runpy
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

FIXED_REVISION = "b2f685a9bdbc32ba70f3405b249ef8e268497d34"


def asset_response(body, mime):
    def fulfill(route):
        route.fulfill(body=body, content_type=f"{mime}; charset=utf-8")

    return fulfill


def mock_frontend(page, candidate):
    for route, source, mime in (
        ("**/js/main.js", "public/js/main.js", "text/javascript"),
        ("**/style.css", "public/style.css", "text/css"),
    ):
        body = (candidate / source).read_text(encoding="utf-8")
        page.route(route, asset_response(body, mime))
    page.route("**/api/weather", lambda request: request.fulfill(json={}))


def read_notice(page, url, helpers, *, reduce_notice):
    request = "**/api/events?*"
    page.route(request, lambda route: route.fulfill(status=503, json={"error": "local fixture"}))
    page.goto(url, wait_until="domcontentloaded")
    replay = page.get_by_title("回放", exact=True)
    expect(replay).to_be_visible()
    replay.focus()
    page.keyboard.press("Enter")
    notice = page.locator(".toast").first
    expect(notice).to_be_visible()
    expect(notice.locator("b")).to_have_text("回放加载失败")
    expect(notice.locator("span")).to_have_text("请再次选择「回放」重试。")
    arrival = notice.evaluate(helpers["STYLE"])
    dismissal = notice.evaluate(helpers["DISMISSAL"])
    expected = ("none", "0s") if reduce_notice else ("toastIn", "0.3s")
    assert (arrival["name"], dismissal["duration"]) == expected
    expect(notice).to_have_count(0)
    page.unroute(request)
    page.keyboard.press("Enter")
    expect(page.get_by_text("没有可回放的事件", exact=True)).to_be_visible()
    return {
        "animation": arrival["name"],
        "dismissal": dismissal["duration"],
        "keyboard_retry": True,
    }


def main():
    import subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "server", type=Path, help="Pinned worktree with its dependencies installed."
    )
    parser.add_argument(
        "candidate", type=Path, help="Pinned worktree with the saved patch applied."
    )
    parser.add_argument("round", type=int, choices=(1, 2))
    args = parser.parse_args()
    for repo in (args.server, args.candidate):
        revision = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True)
        if revision.strip() != FIXED_REVISION:
            parser.error(f"Expected Agent Town revision {FIXED_REVISION} in {repo}.")

    helper_file = Path(__file__).resolve().parents[1] / "agent_town_motion/replay.py"
    helpers = runpy.run_path(str(helper_file))
    results = []
    with sync_playwright() as api, api.chromium.launch(args=["--enable-unsafe-swiftshader"]) as web:
        for width, motion in ((390, "reduce"), (1280, "no-preference")):
            with helpers["empty_town"](args.server) as url:
                page = web.new_page(viewport={"width": width, "height": 800}, reduced_motion=motion)
                page.set_default_timeout(12000)
                errors = []
                page.on("pageerror", lambda error, target=errors: target.append(str(error)))
                mock_frontend(page, args.candidate)
                result = read_notice(
                    page, url, helpers, reduce_notice=args.round == 2 and motion == "reduce"
                )
                assert not errors, errors
                results.append({"width": width, "motion": motion, **result})
                page.close()
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
