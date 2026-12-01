"""Build two independent, frozen checks for the public Agent Town event API."""

import json
from pathlib import Path


def event_check(name, probe, event, editable):
    return {
        "id": name,
        "argv": ["node", "--input-type=module", "-"],
        "stdin": Path(__file__).with_name(probe).read_text(encoding="utf-8"),
        "stdout": "PASS\n",
        "inconclusive_exit": 77,
        "on": [event],
        "edit_paths": editable,
    }


def configuration():
    source = ["server/hooks.js", "server/store.js"]
    waiting = event_check("pending-tool", "waiting.mjs", "startup", source)
    waiting["related"] = ["completed-turn"]
    return {
        "goal": "Keep the session dashboard consistent with the observed agent events.",
        "allow": source,
        "max_calls_per_day": 4,
        "agent_timeout": 180,
        "checks": [
            waiting,
            event_check(
                "completed-turn", "completion.mjs", "session.completed", ["server/store.js"]
            ),
        ],
    }


if __name__ == "__main__":
    print(json.dumps(configuration(), indent=2))
