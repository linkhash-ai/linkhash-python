"""Printing lines made from what receipts say, so nothing in them can move the terminal's cursor or forge a line."""

import sys
from typing import TextIO


def shown(text: str) -> str:
    """Return `text` with each character that isn't printable (the C0 and C1 controls, DEL, line and paragraph
    separators, direction overrides) written as its Python escape, such as \\x1b."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def say(line: str, file: TextIO | None = None) -> None:
    """Print one line of output, made safe with `shown()`: a receipt's value can't end the line or rewrite it."""
    print(shown(line), file=file or sys.stdout)
