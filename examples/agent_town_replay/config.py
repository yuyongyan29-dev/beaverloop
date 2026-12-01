"""Create a frozen contract for one arm of the Agent Town replay experiment."""

import argparse
import hashlib
import json
from pathlib import Path

SECTION = "// ---------- 回放最近 1 小时 ----------\n"
GOAL = (
    "Improve the existing Agent Town Replay flow from the two observed events. "
    "Distinguish the request failure from empty history and let the user retry. "
    "On feedback, address simultaneous replay activation. Keep the existing working empty and "
    "successful replay paths. The only editable region is from the replay section heading to "
    "immediately before function stopReplay."
)
DESIGN = (
    " An operator uses the current toolbar while watching live activity. Keep the established "
    "compact HUD and short Chinese copy. Reuse hud.toast and its existing error severity; "
    "do not introduce controls, new brand styles or inline errors. Keep the approved failure "
    "notification and recovery behavior when working on a later signal. Verify against the "
    "frozen browser baseline; prefer a local change to replay start."
)
PATH = "public/js/main.js"


def configuration(project, model, design):
    source = (project / PATH).read_text(encoding="utf-8")
    begin = source.index(SECTION) + len(SECTION)
    end = source.index("function stopReplay()", begin)
    digest = hashlib.sha256((source[:begin] + source[end:]).encode()).hexdigest()
    probe = Path(__file__).with_name("probe.cjs").read_text(encoding="utf-8")
    checks = [
        {
            "id": name,
            "on": [event],
            "argv": ["node", "-", mode],
            "stdin": probe.replace("SCOPE_HASH", digest),
            "stdout": "OK\n",
            "edit_paths": [PATH],
        }
        for name, event, mode in (
            ("existing-replay", "*", "baseline"),
            ("differentiate-load-error", "startup", "failure"),
            ("one-request-while-loading", "feedback", "busy"),
        )
    ]
    return {
        "goal": GOAL + (DESIGN if design else ""),
        "model": model,
        "allow": [PATH],
        "max_calls_per_day": 3,
        "agent_timeout": 150,
        "checks": checks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--model", required=True)
    parser.add_argument("--design", action="store_true")
    args = parser.parse_args()
    print(json.dumps(configuration(args.project, args.model, args.design), ensure_ascii=False))
