"""Exercise the project's real list generator for the documented Animate.css revision."""

import hashlib
import subprocess
import sys
from html.parser import HTMLParser


class Menu(HTMLParser):
    def __init__(self):
        super().__init__()
        self.current = None
        self.names = []
        self.buttons = []
        self.copies = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "li" and "data-animation" in fields:
            self.current = fields["data-animation"]
            self.names.append(self.current)
        if self.current is None or tag != "button" or "disabled" in fields:
            return
        self.register_button(fields)

    def register_button(self, fields):
        classes = fields.get("class", "").split()
        if "copy-icon" in classes:
            self.copies.append(self.current)
        if (
            "animation-item--title" in classes
            and fields.get("type") == "button"
            and not fields.get("tabindex", "").startswith("-")
        ):
            self.buttons.append(self.current)

    def handle_endtag(self, tag):
        if tag == "li":
            self.current = None


def main():
    code = "process.stdout.write(require('./docsSource/compileAnimationList')())"
    result = subprocess.run(
        ["node", "--jitless", "-e", code], capture_output=True, text=True, check=False
    )
    if result.returncode:
        print("UNCONFIRMED the documentation menu could not be generated")
        return 77
    menu = Menu()
    menu.feed(result.stdout)
    expected = "8d2bd4b4195f2435bd6644aad28d2460188a76994628f22d53c3a97fc67149ac"
    if (
        hashlib.sha256(repr(menu.names).encode()).hexdigest() != expected
        or menu.copies != menu.names
    ):
        print("FAIL preserve the original animation choices, order and separate copy buttons")
        return 1
    if menu.buttons != menu.names:
        print(
            f"FAIL only {len(menu.buttons)} of {len(menu.names)} animation choices are keyboard buttons"
        )
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
