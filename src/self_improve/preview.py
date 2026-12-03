"""Generate an offline comparison from the frozen project renderer."""

from __future__ import annotations

import re
from html import escape, unescape
from pathlib import Path
from string import Template

from .project import LoopError
from .sandbox import run_probe

_PREVIEW_POLICY = (
    "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "form-action 'none'; base-uri 'none'"
)
_PREVIEW_METADATA = f'<meta http-equiv="Content-Security-Policy" content="{_PREVIEW_POLICY}">'
_PREVIEW_TEMPLATE = Path(__file__).with_name("preview.html")
_LABELS = {
    "en": {
        "title": "Review changes", "view": "View", "original_label": "Before",
        "proposal_label": "Proposed", "side_by_side": "Side by side (half width each)",
        "stacked": "Stacked",
    },
    "zh-CN": {
        "title": "体验改动对照", "view": "查看方式", "original_label": "改动前",
        "proposal_label": "本轮方案", "side_by_side": "并排对照（各占半宽）",
        "stacked": "上下对照",
    },
}
PREVIEW_LANGUAGES = tuple(_LABELS)
# Captures only the two escaped fragments produced by the original standalone file.
_LEGACY_COMPARISON = re.compile(
    re.escape(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width"><title>体验改动对照</title>'
        '<style>body{font:16px system-ui;margin:1rem}'
        'main{display:flex;gap:1rem;flex-wrap:wrap}section{flex:1 1 22rem}'
        'iframe{width:100%;height:72vh;border:1px solid #aaa}</style>'
        '<main><section><h2>改动前</h2><iframe sandbox title="改动前" srcdoc="'
        + escape(_PREVIEW_METADATA, quote=True)
    )
    + r'([^"<>]*)'
    + re.escape(
        '"></iframe></section><section><h2>本轮方案</h2>'
        '<iframe sandbox title="本轮方案" srcdoc="'
        + escape(_PREVIEW_METADATA, quote=True)
    )
    + r'([^"<>]*)'
    + re.escape('"></iframe></section></main></html>')
)


def render(root: Path, command: list[str], timeout: int) -> str:
    result = run_probe(root, tuple(command), "", timeout)
    if result.returncode or not result.stdout.strip():
        raise LoopError("The preview renderer must produce an HTML fragment on stdout.")
    return result.stdout


def _wrapper(language: str) -> str:
    template = Template(_PREVIEW_TEMPLATE.read_text(encoding="utf-8"))
    return template.substitute(language=language, **_LABELS[language], before="$before", after="$after")


def comparison(original: str, proposal: str, *, language: str = "zh-CN") -> str:
    # Keep the saved format stable for comparisons with previously reviewed rounds.
    # Each version has its own opaque origin. The surrounding file never executes
    # project JavaScript and never grants a preview access to the controller.
    return Template(_wrapper(language)).substitute(
        before=escape(_PREVIEW_METADATA + original, quote=True),
        after=escape(_PREVIEW_METADATA + proposal, quote=True),
    )


def _archived_wrapper() -> re.Pattern[str]:
    # The current wrapper and its older styles share the same markup and escaped snapshots.
    template = _wrapper("zh-CN")
    head, style = template.split("<style>", 1)
    _, body = style.split("</style>", 1)
    snapshot = re.escape(escape(_PREVIEW_METADATA, quote=True)) + r'([^"<>]*)'
    tail = re.escape("</style>" + body).replace(r"\$before", snapshot).replace(r"\$after", snapshot)
    return re.compile(re.escape(head + "<style>") + r"[^<>]*" + tail)


def _comparison_snapshots(document: str) -> tuple[str, str] | None:
    match = _LEGACY_COMPARISON.fullmatch(document) or _archived_wrapper().fullmatch(document)
    if match is None:
        return None
    before, after = match.groups()
    original, proposal = unescape(before), unescape(after)
    if escape(original, quote=True) != before or escape(proposal, quote=True) != after:
        return None
    return original, proposal


def same_comparison(previous: str | None, current: str | None) -> bool:
    """Compare project snapshots separately from BeaverLoop's preview controls."""
    if previous == current:
        return True
    if previous is None or current is None:
        return False
    snapshots = _comparison_snapshots(previous)
    return snapshots is not None and snapshots == _comparison_snapshots(current)


def reopen_comparison(document: str, *, language: str = "en") -> str:
    """Display previously verified snapshots without rerunning the project renderer."""
    snapshots = _comparison_snapshots(document)
    return comparison(*snapshots, language=language) if snapshots is not None else document
