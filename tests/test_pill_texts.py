"""What the app says on the pill fits the pill."""

from __future__ import annotations

import ast
from pathlib import Path

SOURCES = Path(__file__).resolve().parent.parent / "src" / "traductor"
LONGEST = len("Preparando nuestra voz...")  # the pill's status is as wide as this (`.tr-status`)


def _written(node: ast.expr) -> str:
    """The text of a message, with each name put into it counted as ten letters."""
    if isinstance(node, ast.JoinedStr):
        return "".join(str(part.value) if isinstance(part, ast.Constant) else "x" * 10 for part in node.values)
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def test_no_message_on_the_pill_is_cut_short() -> None:
    said = []
    for source in SOURCES.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "busy_message":
                parts = [node.value.body, node.value.orelse] if isinstance(node.value, ast.IfExp) else [node.value]
                said += [_written(part) for part in parts]

    assert "Preparando nuestra voz..." in said
    assert [text for text in said if len(text) > LONGEST] == []
