"""Small, reusable experience checks drawn from the project's runnable cases."""

from __future__ import annotations

from typing import TypedDict


class ExperienceCase(TypedDict):
    task: str
    verification: str
    example: str


CASES: dict[str, ExperienceCase] = {
    "retry": {
        "task": "An operation was retried after its first response was lost.",
        "verification": "Submit the same logical request twice. Compare the resulting artifact, its contents and the number of writes.",
        "example": "examples/report/config.json",
    },
    "explicit-empty": {
        "task": "A user intentionally submitted an empty input while another input source was available.",
        "verification": "Exercise explicit empty, absent, and populated inputs independently. Check which source actually supplied the result.",
        "example": "examples/mistune/empty_message.py",
    },
    "latency": {
        "task": "A common input repeatedly pays for processing it does not require.",
        "verification": "Preserve output on both the common and special paths. Compare repeated samples with a same-input reference on the same machine.",
        "example": "examples/mistune/tab_cost.py",
    },
    "form-navigation": {
        "task": "A static form field has no accessible name, or an in-page link has no unique destination.",
        "verification": "Keep the original controls and navigation reachable, check field names and whether a reader can reach each navigation target, and present the rendered difference for review.",
        "example": "tests/test_web_entry.py",
    },
    "status-motion": {
        "task": "A waiting indicator or temporary notice still moves when the user requests reduced motion.",
        "verification": "Trigger the real status and notice under both motion preferences. Check their message, animation and dismissal. Recheck the waiting indicator when improving the notice.",
        "example": "examples/agent_town_motion/README.md",
    },
    "keyboard-motion": {
        "task": "A pointer can start an animation that keyboard users cannot select or play.",
        "verification": "Navigate from the page entry with Tab and activate the named control. Read the target animation in the browser. Compare pointer and keyboard playback on narrow and wide screens with normal and reduced motion.",
        "example": "examples/animate_css/README.md",
    },
    "empty-state": {
        "task": "A user needs to distinguish an empty selection from a populated one.",
        "verification": "Render the empty and non-empty states with more than one nonzero input. Read the visible text of the intended element.",
        "example": "examples/devices/config.json",
    },
}


def case_context(ids: list[str]) -> list[ExperienceCase]:
    return [CASES[identifier] for identifier in dict.fromkeys(ids)]
