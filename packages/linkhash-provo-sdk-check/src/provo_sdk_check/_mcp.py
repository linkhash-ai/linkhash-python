"""What Provo reads from the MCP SDK, for UCP over MCP: a tool result's structured content and text."""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import _imports, _read

if TYPE_CHECKING:
    from ._report import Checks

DIST = PACKAGE = "mcp"
FIELDS = {
    "mcp.types.CallToolResult": {
        "structuredContent": "a checkout in a tool result is read from its text instead, when there is one",
        "content": "a tool result's text isn't read",
        "isError": "a refused tool call reads as a checkout",
    },
    "mcp.types.TextContent": {"text": "a tool result's text isn't read"},
}


def check(c: Checks) -> None:
    _imports.check(c, PACKAGE)
    for path, fields in FIELDS.items():
        model = _read.find(path)
        c.need(model is not None, path, "the MCP SDK", "Provo can't read a tool's result")
        for name, then in fields.items() if model is not None else ():
            c.need(_read.has_field(model, name), f"{path.rsplit('.', 1)[1]}.{name}", path, then)
