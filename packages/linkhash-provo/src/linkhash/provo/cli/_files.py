"""Reading what the command is given: a file of receipts, one per line, and text files."""

from pathlib import Path

from linkhash.core.parse import parse_strict


def read_lines(path: str | Path) -> tuple[list[bytes], list[int]]:
    """The file's non-blank lines, and each one's line number (from 1)."""
    try:
        raw = Path(path).read_bytes().split(b"\n")
    except OSError as e:
        raise ValueError(f"can't read {path}: {e.strerror or e}") from e
    numbered = [(n, line) for n, line in enumerate(raw, 1) if line.strip()]
    return [line for _, line in numbered], [n for n, _ in numbered]


def readable_receipts(lines: list[bytes], line_of: list[int]) -> tuple[list[dict], list[int]]:
    """The receipts that can be read, and the line each is on: the chain check already reported the others."""
    receipts, numbered = [], []
    for line, n in zip(lines, line_of, strict=True):
        try:
            receipts.append(parse_strict(line))
            numbered.append(n)
        except ValueError:
            continue
    return receipts, numbered


def read_text(path: str | Path, what: str) -> str:
    """The file's text, stripped. Raises ValueError naming `what` when it can't be read."""
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ValueError(f"can't read {what} ({path}): {e.strerror or e}") from e
