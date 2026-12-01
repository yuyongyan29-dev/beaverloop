"""Print a frozen verification configuration for the Zod JSON Schema trial."""

import json
from pathlib import Path

processor = "packages/zod/src/v4/core/json-schema-processors.ts"
probe = Path(__file__).with_name("probe.mjs").read_text(encoding="utf-8")
node = [
    "node",
    "--experimental-transform-types",
    "--disable-warning=ExperimentalWarning",
    "--input-type=module",
    "-",
]

if __name__ == "__main__":
    print(json.dumps({
        "goal": (
            "Keep Zod v4 JSON Schema exports faithful to runtime validation across schema targets. "
            "Use the independent public API observations and keep unrelated conversions stable."
        ),
        "allow": [processor],
        "model": "gpt-6.2-sol",
        "max_calls_per_day": 4,
        "agent_timeout": 300,
        "check_timeout": 25,
        "checks": [
            {
                "id": check,
                "edit_paths": [processor],
                "argv": [*node, check],
                "stdin": probe,
                "stdout": "OK\n",
                "inconclusive_exit": 77,
                "on": [event],
            }
            for check, event in (("tuple", "startup"), ("pattern", "schema.pattern"))
        ],
    }, indent=2))
