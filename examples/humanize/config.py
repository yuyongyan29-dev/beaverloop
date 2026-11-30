"""Build separate, frozen public-API checks for two historical humanize changes."""

import json
from pathlib import Path


def configuration():
    source = "src/humanize/number.py"
    check_script = Path(__file__).with_name("fractional.py").read_text(encoding="utf-8")
    cases = [
        ("startup", [-1.3, -2.5, -0.5], ["-1 3/10", "-2 1/2", "-1/2"]),
        (
            "rounding",
            [0, 0.0, 2.9999999, 0.9999999, -2.9999999],
            ["0", "0", "3", "1", "-3"],
        ),
    ]
    return {
        "goal": (
            "Maintain the human-readable number formatting API. There are two cases, "
            "case-01 and case-02. Use only the evidence provided for the current event."
        ),
        "model": "gpt-6.2-sol",
        "agent_timeout": 180,
        "allow": [source],
        "checks": [
            {
                "id": f"case-{index:02d}",
                "on": [event],
                "edit_paths": [source],
                "argv": ["python3", "-I", "-S", "-B", "-", json.dumps(inputs)],
                "stdin": check_script,
                "stdout": json.dumps(expected) + "\n",
            }
            for index, (event, inputs, expected) in enumerate(cases, start=1)
        ],
    }


if __name__ == "__main__":
    print(json.dumps(configuration(), indent=2))
