"""Verify a locally built Animate.css documentation site in Playwright's Chromium."""

import argparse
import json
import mimetypes
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

ORIGIN = "https://animate.test"
CONTROL = '[data-animation="bounce"] .animation-item--title'
TARGET = ".callout-title"


def route_site(route, root):
    url = urlsplit(route.request.url)
    file = (root / unquote(url.path).lstrip("/")).resolve()
    if url.netloc != "animate.test" or url.scheme != "https" or not file.is_relative_to(root):
        return route.abort()
    if not file.is_file():
        return route.fulfill(status=404, body="")
    mime = "text/javascript" if file.suffix == ".mjs" else mimetypes.guess_type(file)[0]
    return route.fulfill(content_type=mime or "application/octet-stream", body=file.read_bytes())


def tab_to(page, locator):
    seen = set()
    for _ in range(350):
        page.keyboard.press("Tab")
        if locator.evaluate("node => node === document.activeElement"):
            return True
        index = page.evaluate(
            "Array.from(document.querySelectorAll('*')).indexOf(document.activeElement)"
        )
        if index in seen:
            break
        seen.add(index)
    return False


def play(context, method):
    page = context.new_page()
    try:
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/index.html")
        page.wait_for_function(
            "document.querySelector('.callout-subtitle').classList.contains('animate__animated')"
        )
        page.wait_for_function(
            "!document.querySelector('.callout-title').classList.contains('animate__animated')"
        )
        page.locator(TARGET).evaluate("""node => {
            window.playback = null;
            node.addEventListener('animationstart', event => {
                if (event.target === node && event.animationName === 'bounce') {
                    window.playback = node.getAnimations().find(
                        animation => animation.animationName === 'bounce'
                    )?.effect.getTiming().duration;
                }
            });
        }""")
        menu = page.get_by_role("button", name="See animations")
        if menu.is_visible():
            if method == "pointer":
                menu.click()
            else:
                if not tab_to(page, menu):
                    return {"failure": "Cannot reach the animation menu by keyboard"}
                page.keyboard.press("Enter")
            page.wait_for_function(
                "document.documentElement.classList.contains('animationList-active')"
            )
        control = page.locator(CONTROL)
        if method == "pointer":
            control.click()
        else:
            if not tab_to(page, control):
                return {"failure": "Cannot reach bounce by keyboard"}
            if not control.evaluate(
                "el => el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none'"
            ):
                return {"failure": "The animation button has no visible focus outline"}
            page.keyboard.press(method)
        page.wait_for_function("typeof window.playback === 'number'")
        return {"animation": "bounce", "duration_ms": page.evaluate("window.playback")}
    finally:
        page.close()


def check_scenario(browser, root, width, motion):
    with browser.new_context(
        viewport={"width": width, "height": 850},
        reduced_motion=motion,
        service_workers="block",
    ) as context:
        context.route("**/*", lambda r: route_site(r, root))
        actual = {method: play(context, method) for method in ("pointer", "Enter", "Space")}
    expected = {
        "animation": "bounce",
        "duration_ms": 1 if motion == "reduce" else 1000,
    }
    ok = all(outcome == expected for outcome in actual.values())
    print(
        json.dumps({"width": width, "motion": motion, "actions": actual, "passed": ok}),
        flush=True,
    )
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "site", type=Path, help="Directory containing the built docs/index.html, or docs itself."
    )
    args = parser.parse_args()
    root = args.site.resolve()
    if (root / "docs/index.html").is_file():
        root = root / "docs"
    if not (root / "index.html").is_file():
        parser.error("Choose a built Animate.css documentation directory.")
    passed = True
    with sync_playwright() as client:
        browser = client.chromium.launch(
            executable_path=client.chromium.executable_path, chromium_sandbox=True
        )
        try:
            for width in (390, 1280):
                for motion in ("no-preference", "reduce"):
                    ok = check_scenario(browser, root, width, motion)
                    passed = passed and ok
        finally:
            browser.close()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
