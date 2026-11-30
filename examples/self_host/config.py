"""Print a trial configuration for the published v0.1.2 baseline."""

import json
from pathlib import Path


def configuration():
    return {
        "goal": "Improve the controller based on the currently observed failing contract.",
        "allow": ["src/self_improve/engine.py"],
        "model": "gpt-6.2-sol",
        "max_calls_per_day": 6,
        "agent_timeout": 240,
        "checks": [
            {
                "id": name,
                "argv": ["python3", "-", name],
                "stdin": Path(__file__).with_name(file).read_text(),
                "stdout": "OK\n",
                "on": [event],
            }
            for name, event, file in [
                ("guard-history", "startup", "probe.py"),
                ("urgent-first", "runtime.error", "priority.py"),
            ]
        ],
    }


if __name__ == "__main__":
    print(json.dumps(configuration(), indent=2))
