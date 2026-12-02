"""Discover source-level checks for small, directly usable static HTML entry pages."""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path, PurePosixPath

from .project import git


def _inspect_page(source: str) -> tuple[dict[str, int], list[str]]:
    """Return frozen interaction counts and observable failures for a simple HTML document."""
    import re
    from collections import Counter, defaultdict
    from html.parser import HTMLParser
    from xml.etree.ElementTree import Element, TreeBuilder

    class Reader(HTMLParser):
        void = (
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        )

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.tree = TreeBuilder()
            self.tree.start("document", {})
            self.stack: list[str] = []
            self.size = 0

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            fields = {key: value or "" for key, value in attrs}
            self.size += 1
            if (
                len(fields) != len(attrs)
                or self.size > 1000
                or len(self.stack) > 48
                or tag
                in {
                    "script",
                    "template",
                    "noscript",
                    "iframe",
                    "base",
                    "object",
                    "embed",
                    "slot",
                    "dialog",
                    "details",
                    "select",
                    "datalist",
                    "output",
                }
                or "-" in tag
                or "is" in fields
                or "contenteditable" in fields
                or any(k.startswith(("on", "v-", "ng-", "x-", "hx-", "@", ":")) for k in fields)
                or (tag == "link" and "stylesheet" in fields.get("rel", "").lower().split())
            ):
                raise ValueError("dynamic, styled, or complex document")
            if tag == "form" and "form" in self.stack:
                raise ValueError("nested forms")
            self.tree.start(tag, fields)
            if tag in self.void:
                self.tree.end(tag)
            else:
                self.stack.append(tag)

        def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag not in self.void:
                raise ValueError("ambiguous self-closing element")
            self.handle_starttag(tag, attrs)

        def handle_endtag(self, tag: str) -> None:
            if not self.stack or self.stack.pop() != tag:
                raise ValueError("HTML needs browser error recovery")
            self.tree.end(tag)

        def handle_data(self, data: str) -> None:
            self.tree.data(data)

    if any(marker in source for marker in ("{{", "{%", "<%", "<?", "<!--#")):
        raise ValueError("templated document")
    reader = Reader()
    reader.feed(source)
    reader.close()
    if reader.stack:
        raise ValueError("unclosed elements")
    reader.tree.end("document")
    document = reader.tree.close()
    parents = {child: parent for parent in document.iter() for child in parent}
    by_id: dict[str, list[Element]] = {}
    for node in document.iter():
        if identifier := node.get("id"):
            by_id.setdefault(identifier, []).append(node)
        if node.tag == "style" and re.search(
            r"@import|display\s*:\s*none|visibility\s*:|content\s*:",
            "".join(node.itertext()),
            re.IGNORECASE,
        ):
            raise ValueError("computed styles affect accessibility")

    def ancestors(node: Element) -> list[Element]:
        chain = [node]
        while node in parents:
            node = parents[node]
            chain.append(node)
        return chain

    def visible(chain: list[Element]) -> bool:
        return not any(
            "hidden" in node.attrib
            or "inert" in node.attrib
            or node.get("aria-hidden", "").lower() == "true"
            or ("disabled" in node.attrib and node.tag in {"fieldset", "input", "textarea"})
            or re.search(
                r"display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)",
                node.get("style", ""),
                re.IGNORECASE,
            )
            for node in chain
        )

    def text(node: Element) -> str:
        if node.tag == "label" and any(item.text for item in node.iter("textarea")):
            raise ValueError("label includes an editable value")
        parts = ["".join(node.itertext())]
        parts.extend(image.get("alt", "") for image in node.iter("img"))
        return " ".join(" ".join(parts).split())

    inventory: Counter[str] = Counter()
    failures: list[str] = []
    forms = list(document.iter("form"))
    labels = list(document.iter("label"))
    for label in labels:
        if sum(1 for item in label.iter() if item.tag in {"input", "textarea", "button"}) > 1:
            raise ValueError("label contains multiple form controls")
    legacy: dict[str, list[Element]] = defaultdict(list)
    for anchor in document.iter("a"):
        legacy[anchor.get("name", "")].append(anchor)

    # Page styles can override the HTML hidden attribute and inline declarations.
    layout_rule = re.compile(
        r"(?<![\w-])(?:display|all|content-visibility|visibility)\s*:", re.IGNORECASE
    )
    styled_layout = any(
        layout_rule.search("".join(style.itertext())) for style in document.iter("style")
    )

    def inline_display(style: str) -> str:
        # Strings and comments can contain text that looks like a declaration.
        plain = re.sub(
            r"""/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'""",
            lambda token: " " if token[0].startswith("/*") else "?",
            style,
            flags=re.DOTALL,
        )
        parts = plain.split(";")
        declarations = [part.strip() for part in parts if layout_rule.match(part.lstrip())]
        if not declarations:
            return ""
        # A semicolon inside a function is not a declaration boundary.
        if any(part.count("(") != part.count(")") for part in parts):
            raise ValueError("fragment destination needs computed styles")
        match = re.fullmatch(
            r"display\s*:\s*([a-z-]+)(?:\s*!\s*important)?", declarations[0], re.IGNORECASE
        )
        if len(declarations) != 1 or not match:
            raise ValueError("fragment destination needs computed styles")
        return match[1].lower()

    def hidden_destination(node: Element) -> bool:
        display = inline_display(node.get("style", ""))
        if "hidden" not in node.attrib and display != "none":
            return False
        if styled_layout:
            raise ValueError("fragment destination needs computed styles")
        if display == "none":
            return True
        if display:
            raise ValueError("fragment destination overrides its hidden layout")
        if node.get("hidden", "").lower() == "until-found":
            if node.tag not in {"section", "article", "div", "main", "aside", "p", "nav"}:
                raise ValueError("fragment destination needs browser reveal")
            return False
        return True

    def check_destination(caption: str, fragment: str) -> None:
        targets = by_id.get(fragment[1:]) or legacy[fragment[1:]]
        if len(targets) != 1:
            failures.append(
                f"link {caption!r} targets {fragment!r} with {len(targets)} destinations"
            )
        elif any(hidden_destination(item) for item in ancestors(targets[0])):
            failures.append(f"link {caption!r} targets hidden destination {fragment!r}")

    for node in document.iter():
        if node.tag not in {"a", "input", "textarea"}:
            continue
        chain = ancestors(node)
        if not visible(chain):
            continue
        if node.tag == "a":
            fragment = node.get("href", "").strip()
            if (
                not re.fullmatch(r"#[A-Za-z_][A-Za-z0-9.:_-]{0,95}", fragment)
                or fragment.lower() == "#top"
            ):
                continue
            caption = (
                node.get("aria-label", "").strip() or text(node) or node.get("title", "").strip()
            )
            if not caption or len(caption) > 160 or "download" in node.attrib:
                continue
            inventory["link " + caption] += 1
            check_destination(caption, fragment)
            continue

        kind = "textarea" if node.tag == "textarea" else node.get("type", "text").lower()
        if kind in {"hidden", "submit", "button", "reset", "image"}:
            continue
        if kind not in {
            "text",
            "search",
            "email",
            "tel",
            "url",
            "password",
            "number",
            "textarea",
        } or any(key in node.attrib for key in ("role", "form", "list")):
            raise ValueError("complex form control")
        owner = next((forms.index(parent) + 1 for parent in chain if parent.tag == "form"), 0)
        key = f"form {owner} {kind}"
        inventory[key] += 1
        field = node.get("name", "")
        if field:
            inventory[f"{key} name={field}"] += 1
        if any(node.get(k, "").strip() for k in ("aria-label", "title", "placeholder")):
            continue
        labelled_by = node.get("aria-labelledby", "").split()
        if labelled_by:
            if all(len(by_id.get(i, [])) == 1 and text(by_id[i][0]) for i in labelled_by):
                continue
            raise ValueError("complex referenced accessible name")
        identifier = node.get("id")
        if identifier and len(by_id[identifier]) != 1:
            raise ValueError("ambiguous form field identifier")
        associated = [
            label
            for label in labels
            if (identifier and label.get("for") == identifier)
            or (label in chain and "for" not in label.attrib)
        ]
        if associated:
            if any(text(label) for label in associated):
                continue
            raise ValueError("label requires browser name computation")
        failures.append(
            f"form {owner} {kind} field {field or identifier or '(unnamed)'!r} lacks an accessible name"
        )
    if len(inventory) > 80:
        raise ValueError("too many static interactions")
    return dict(inventory), failures


_RUN_CHECK = """
from pathlib import Path
import json
import sys

try:
    entry = Path(sys.argv[1].removeprefix('--entry='))
    if entry.stat().st_size > 60000:
        raise ValueError('entry exceeds the static preview limit')
    current, failures = _inspect_page(entry.read_text(encoding='utf-8'))
    expected = json.loads(sys.argv[2])
    if any(current.get(key, 0) < count for key, count in expected.items()):
        raise ValueError('a frozen field or navigation link is no longer available')
except (OSError, ValueError, AssertionError, RecursionError) as exc:
    print('UNCONFIRMED', str(exc)[:200])
    sys.exit(77)
if failures:
    print('FAIL', ' | '.join(failures[:4]))
    sys.exit(1)
print('PASS')
"""


def _html_entry_name(name: str) -> bool:
    return (
        PurePosixPath(name).suffix.lower() in {".html", ".htm"}
        and bool(re.fullmatch(r"[\w./-]+", name))
        and not name.startswith(("-", "."))
    )


def _static_entries(names: set[str], entry: str | None) -> list[str]:
    if entry is not None:
        return [entry] if entry in names and _html_entry_name(entry) else []
    directories = {"public", "docs", "web", "site", "www"}
    candidates = []
    for name in names:
        path = PurePosixPath(name)
        if _html_entry_name(name) and path.parent.as_posix() in directories | {"."}:
            candidates.append(name)
    candidates.sort(
        key=lambda n: (PurePosixPath(n).stem.casefold() != "index", len(PurePosixPath(n).parts), n)
    )
    return candidates[:24]


def static_checks(
    repo: Path, revision: str, names: set[str], *, entry: str | None = None
) -> list[dict[str, object]]:
    """Freeze entry-page checks from Git objects without executing project code."""
    base = git(repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").strip()
    runner = "from __future__ import annotations\n" + inspect.getsource(_inspect_page) + _RUN_CHECK
    checks = []
    for name in _static_entries(names, entry):
        tree = git(repo, "ls-tree", "--full-tree", "-lz", base, "--", name)
        if not tree or not tree.startswith(("100644 blob ", "100755 blob ")):
            continue
        if int(tree.split("\t", 1)[0].split()[-1]) > 60_000:
            continue
        try:
            inventory, _ = _inspect_page(git(repo, "cat-file", "blob", f"{base}:{name}"))
        except (ValueError, AssertionError, RecursionError):
            continue
        if not inventory:
            continue
        frozen = json.dumps(inventory, sort_keys=True)
        if len(frozen) > 6000:
            continue
        digest = hashlib.sha256(name.encode()).hexdigest()[:12]
        check_id = f"auto-html-{digest}"
        checks.append(
            {
                "id": check_id,
                "argv": ["python3", "-I", "-S", "-B", "-c", runner, "--entry=" + name, frozen],
                "stdout": "PASS\n",
                "inconclusive_exit": 77,
                "edit_paths": [name],
                "preview": ["cat", name],
                "area": check_id,
                "cases": ["form-navigation"],
            }
        )
        if len(checks) == 4:
            break
    return checks
