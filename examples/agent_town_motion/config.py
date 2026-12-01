"""Print a BeaverLoop v0.3.2 trial for the pinned Agent Town stylesheet."""

import argparse
import json
from pathlib import Path

STYLESHEET = "public/style.css"
RENDER = """from pathlib import Path
css = Path("public/style.css").read_text(encoding="utf-8")
print("<style>" + css + "</style>")
print('<main style="padding:24px"><div class="bubble" style="width:fit-content">!</div>'
      '<div class="toast" style="margin-top:24px"><b>等待确认</b>'
      '<span>这是本地试跑的通知</span></div></main>')
"""


def configuration(*, include_case=False):
    source = Path(__file__).with_name("check.py").read_text(encoding="utf-8")
    checks = []
    for identifier, event, area in (
        ("default-motion-unchanged", "*", "default"),
        ("stop-waiting-bob", "startup", "badge"),
        ("reduce-notice-motion", "feedback", "toast"),
    ):
        check = {
            "id": identifier,
            "on": [event],
            "edit_paths": [STYLESHEET],
            "argv": ["python3", "-I", "-", area],
            "stdin": source,
            "stdout": "OK\n",
        }
        if area != "default":
            check.update(area=area, preview=["python3", "-c", RENDER])
            if include_case:
                check["cases"] = ["status-motion"]
        checks.append(check)
    return {
        "goal": (
            "Respect reduced motion in the currently failing control. Preserve the pinned default "
            "stylesheet byte for byte. Append only scoped prefers-reduced-motion: reduce rules "
            "setting animation, transition or transform to none. Keep the status information, "
            "normal motion and unrelated controls working."
        ),
        "allow": [STYLESHEET],
        "max_calls_per_day": 4,
        "agent_timeout": 180,
        "checks": checks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--status-motion", action="store_true", help="Include the motion case from a source build"
    )
    args = parser.parse_args()
    print(json.dumps(configuration(include_case=args.status_motion), ensure_ascii=False, indent=2))
