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


def comparison(original: str, proposal: str) -> str:
    # Each version has its own opaque origin. The surrounding file never executes
    # project JavaScript and never grants a preview access to the controller.
    template = Template(Path(__file__).with_name("preview.html").read_text(encoding="utf-8"))
    return template.substitute(
        before=escape(_PREVIEW_METADATA + original, quote=True),
        after=escape(_PREVIEW_METADATA + proposal, quote=True),
    )


def reopen_comparison(document: str) -> str:
    """Display previously verified snapshots without rerunning the project renderer."""
    match = _LEGACY_COMPARISON.fullmatch(document)
    if match is None:
        return document
    before, after = match.groups()
    original, proposal = unescape(before), unescape(after)
    if escape(original, quote=True) != before or escape(proposal, quote=True) != after:
        return document
    return comparison(original, proposal)
