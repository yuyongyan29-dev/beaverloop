"""Frozen source check for the reduced-motion trial on Agent Town b2f685a."""

import hashlib
import re
import sys
from pathlib import Path

ORIGINAL_BYTES = 19364
ORIGINAL_SHA256 = "d5ed193561c0b8ffd764b253703067e6dbab41819db7e33d91fedc4ce05cf10b"
TARGETS = {".bubble", ".toast", ".toast.out"}
MEDIA = re.compile(r"@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{")


def declarations(block):
    values = {}
    for field in block.strip().rstrip(";").split(";"):
        name, separator, value = field.partition(":")
        name, value = name.strip(), value.strip()
        assert separator and name in {"animation", "transition", "transform"} and value == "none", (
            "Limit this trial to disabling motion on its confirmed targets."
        )
        values[name] = value
    return values


def reduced_rules(stylesheet):
    original = stylesheet[:ORIGINAL_BYTES]
    assert hashlib.sha256(original).hexdigest() == ORIGINAL_SHA256, (
        "Preserve the original stylesheet; append only scoped reduced-motion overrides."
    )
    remaining = re.sub(
        r"/\*.*?\*/", "", stylesheet[ORIGINAL_BYTES:].decode(), flags=re.DOTALL
    ).strip()
    rules = {}
    while remaining:
        group = MEDIA.match(remaining)
        assert group, "Place the new rules under prefers-reduced-motion: reduce."
        remaining = remaining[group.end() :].lstrip()
        while not remaining.startswith("}"):
            rule = re.match(r"([^{}]+)\{([^{}]+)\}", remaining)
            assert rule, "Use flat rules for each affected control."
            values = declarations(rule[2])
            for selector in rule[1].split(","):
                selector = selector.strip()
                assert selector in TARGETS, "Limit changes to the waiting badge and notices."
                rules.setdefault(selector, {}).update(values)
            remaining = remaining[rule.end() :].lstrip()
        remaining = remaining[1:].lstrip()
    return rules


def check(area, stylesheet):
    if area not in {"default", "badge", "toast"}:
        raise ValueError(f"Unknown motion check: {area}")
    rules = reduced_rules(stylesheet)
    if area == "badge":
        assert rules.get(".bubble", {}).get("animation") == "none", (
            "With reduced motion the waiting badge still bobs. Keep the visible !."
        )
    if area == "toast":
        assert rules.get(".toast", {}).get("animation") == "none", (
            "With reduced motion the replay notice still slides into view."
        )
        exit_rule = rules.get(".toast.out", {})
        assert exit_rule.get("transition") == exit_rule.get("transform") == "none", (
            "Keep the notice's dismissal and remove its sliding transition in reduced motion."
        )


if __name__ == "__main__":
    check(sys.argv[1], Path("public/style.css").read_bytes())
    print("OK")
