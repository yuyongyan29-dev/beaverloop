"""Replay the pinned app's real waiting badge and notice in a fresh local session."""

import argparse
import json
import os
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

REVISION = "b2f685a9bdbc32ba70f3405b249ef8e268497d34"
STYLE = """element => {
    const style = getComputedStyle(element);
    return {name: style.animationName, duration: style.animationDuration,
            iterations: style.animationIterationCount, text: element.textContent.trim()};
}"""
DISMISSAL = """element => new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { observer.disconnect(); reject(Error('Notice stayed open')); }, 12000);
    const observer = new MutationObserver(() => {
        if (!element.classList.contains('out')) return;
        const style = getComputedStyle(element);
        clearTimeout(timeout);
        observer.disconnect();
        resolve({duration: style.transitionDuration, transform: style.transform, opacity: style.opacity});
    });
    observer.observe(element, {attributes: true, attributeFilter: ['class']});
})"""


def wait_for_listener(server, log, port):
    expected = f"[agent-town] http://localhost:{port}"
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError("The isolated town server exited during startup.")
        if expected in log.read_text(encoding="utf-8").splitlines():
            return
        time.sleep(0.1)
    raise TimeoutError("The isolated town did not announce its listening port.")


@contextmanager
def empty_town(project):
    with socket.socket() as address:
        address.bind(("127.0.0.1", 0))
        port = address.getsockname()[1]
    with tempfile.TemporaryDirectory() as scratch:
        environment = {
            "HOME": scratch,
            "TMPDIR": scratch,
            "PATH": os.environ["PATH"],
            "PORT": str(port),
        }
        log = Path(scratch) / "server.log"
        with (
            log.open("wb") as output,
            subprocess.Popen(
                ["node", "server/index.js"], cwd=project, env=environment, stdout=output
            ) as server,
        ):
            try:
                wait_for_listener(server, log, port)
                yield f"http://127.0.0.1:{port}"
            finally:
                if server.poll() is None:
                    server.terminate()


def observe(page, url):
    response = page.request.get(url + "/api/state", max_redirects=0)
    assert response.ok and response.json()["sessions"] == [], "Expected an empty town."
    page.goto(url, wait_until="domcontentloaded")
    page.get_by_title("回放", exact=True).click()
    notice = page.locator(".toast").filter(has_text="没有可回放的事件").first
    expect(notice).to_be_visible()
    arrival = notice.evaluate(STYLE)
    dismissal = notice.evaluate(DISMISSAL)
    expect(notice).to_have_count(0)
    for kind in ("turnStart", "wait"):
        response = page.request.post(
            url + "/api/ingest",
            max_redirects=0,
            data={
                "agent": "codex",
                "events": [
                    {"sid": "motion-trial", "kind": kind, "cwd": "/demo", "prompt": "本地试跑"}
                ],
            },
        )
        assert response.ok, response.text()
    badge = page.locator(".bubble:visible").filter(has_text="!").first
    expect(badge).to_be_visible(timeout=15000)
    return {"badge": badge.evaluate(STYLE), "notice": arrival, "dismissal": dismissal}


def verify_behavior(result, round_number, preference):
    step = round_number if preference == "reduce" else 0
    badge = result["badge"]
    expected_badge = ("bob", "0.9s", "infinite") if step == 0 else ("none", "0s", "1")
    assert badge["text"] == "!", "The waiting indicator must remain visible."
    assert (badge["name"], badge["duration"], badge["iterations"]) == expected_badge

    notice, dismissal = result["notice"], result["dismissal"]
    assert "没有可回放的事件" in notice["text"], "The replay notice must keep its message."
    timing = (notice["name"], notice["duration"], dismissal["duration"])
    if step < 2:
        assert timing == ("toastIn", "0.3s", "0.3s"), "Expected the original notice animation."
    else:
        assert timing == ("none", "0s", "0s"), "Reduced motion should stop the notice slide."
        assert (dismissal["transform"], dismissal["opacity"]) == ("none", "0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "project", type=Path, help="Clean pinned Agent Town checkout with npm ci completed"
    )
    parser.add_argument("stylesheet", type=Path, help="Baseline or BeaverLoop candidate CSS")
    parser.add_argument("--round", type=int, choices=(0, 1, 2), required=True)
    args = parser.parse_args()
    project = args.project.resolve()
    head = subprocess.check_output(["git", "-C", project, "rev-parse", "HEAD"], text=True).strip()
    if head != REVISION:
        parser.error("Use the documented Agent Town revision.")
    subprocess.run(["git", "-C", project, "diff", "--quiet", "HEAD", "--"], check=True)
    css = args.stylesheet.read_text(encoding="utf-8")
    with (
        sync_playwright() as api,
        api.chromium.launch(args=["--enable-unsafe-swiftshader"]) as browser,
    ):
        for preference in ("no-preference", "reduce"):
            with empty_town(project) as url:
                page = browser.new_page(
                    viewport={"width": 1280, "height": 800}, reduced_motion=preference
                )
                try:
                    page.route("**/api/weather", lambda route: route.fulfill(json={}))
                    page.route(
                        "**/style.css",
                        lambda route: route.fulfill(body=css, content_type="text/css"),
                    )
                    result = observe(page, url)
                    verify_behavior(result, args.round, preference)
                    print(json.dumps({"preference": preference, **result}, ensure_ascii=False))
                finally:
                    page.close()


if __name__ == "__main__":
    main()
