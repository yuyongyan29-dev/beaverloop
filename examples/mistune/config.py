"""Generate frozen checks for yuyongyan29-dev/mistune at the reference below."""

import json
from pathlib import Path

REVISION = "f7ec702edfc1ad5579a76f881238841af266d93c"
CHECKS = [
    ("explicit-empty", "__main__.py", "empty_message.py", "startup"),
    ("tab-cost", "util.py", "tab_cost.py", "performance"),
]


def configuration():
    return {
        "goal": "Improve Markdown conversion using evidence from the CLI and representative documents.",
        "model": "gpt-6.2-sol",
        "agent_timeout": 180,
        "allow": ["src/mistune/" + src for _, src, _, _ in CHECKS],
        "checks": [
            {
                "id": name,
                "edit_paths": ["src/mistune/" + src],
                "argv": ["python3", "-"],
                "stdin": Path(__file__).with_name(probe).read_text(),
                "on": [event],
                "stdout": "OK\n",
            }
            for name, src, probe, event in CHECKS
        ],
    }


if __name__ == "__main__":
    print(json.dumps(configuration(), indent=2))
