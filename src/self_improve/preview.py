"""Generate an offline comparison from the frozen project renderer."""

from __future__ import annotations

from html import escape
from pathlib import Path

from .project import LoopError
from .sandbox import run_probe


def render(root: Path, command: list[str], timeout: int) -> str:
    result = run_probe(root, tuple(command), "", timeout)
    if result.returncode or not result.stdout.strip():
        raise LoopError("The preview renderer must produce an HTML fragment on stdout.")
    return result.stdout


def comparison(original: str, proposal: str) -> str:
    # Each version has its own opaque origin. The surrounding file never executes
    # project JavaScript and never grants a preview access to the controller.
    policy = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'"

    def pane(title: str, fragment: str) -> str:
        content = f'<meta http-equiv="Content-Security-Policy" content="{policy}">{fragment}'
        return (
            f'<section><h2>{title}</h2><iframe sandbox title="{title}" '
            f'srcdoc="{escape(content, quote=True)}"></iframe></section>'
        )

    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width"><title>体验改动对照</title><style>'
        "body{font:16px system-ui;margin:1rem}main{display:flex;gap:1rem;flex-wrap:wrap}"
        "section{flex:1 1 22rem}iframe{width:100%;height:72vh;border:1px solid #aaa}"
        "</style><main>" + pane("改动前", original) + pane("本轮方案", proposal) + "</main></html>"
    )
