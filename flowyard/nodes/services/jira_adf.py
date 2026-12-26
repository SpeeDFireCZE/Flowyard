# SPDX-License-Identifier: AGPL-3.0-or-later
"""Jira Cloud's rich text (Atlassian Document Format) from plain text, and read back as plain text (jira_api.py)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ..values import as_dict

DEEPEST = 60  # levels read of a document: Jira's own editor makes a few


def adf_from_text(text: str) -> dict[str, Any]:
    """Plain text as ADF: paragraphs at blank lines, a line break inside one as a hardBreak."""
    content = []
    for block in str(text or "").replace("\r\n", "\n").split("\n\n"):
        block = block.strip("\n")
        if not block:
            continue
        parts: list[dict[str, Any]] = []
        for number, line in enumerate(block.split("\n")):
            if number:
                parts.append({"type": "hardBreak"})
            if line:
                parts.append({"type": "text", "text": line})
        content.append({"type": "paragraph", "content": parts})
    return {"type": "doc", "version": 1, "content": content}


def _day(attrs: dict[str, Any]) -> str:
    try:
        return datetime.fromtimestamp(int(attrs.get("timestamp")) / 1000, UTC).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


# What stands in a line, by its kind; anything else of a document is a block of its own
INLINE: dict[str, Any] = {
    "text": lambda node, _attrs: str(node.get("text", "")), "hardBreak": lambda _node, _attrs: "\n",
    "date": lambda _node, attrs: _day(attrs), "inlineCard": lambda _node, attrs: str(attrs.get("url") or ""),
    **dict.fromkeys(("mention", "emoji", "status"),
                    lambda _node, attrs: str(attrs.get("text") or attrs.get("shortName") or ""))}
EMPTY = ("paragraph", "heading", "codeBlock", "rule")  # blocks that stay a blank line


def _blocks(node: dict[str, Any], deep: int = 0) -> list[str]:
    kind, attrs = node.get("type"), as_dict(node.get("attrs"))
    children = [child for child in node.get("content") or [] if isinstance(child, dict)]
    if deep > DEEPEST:
        return []
    if not children:
        return [str(attrs["url"])] if attrs.get("url") else [""] if kind in EMPTY else []  # a link shown as a card
    if kind == "tableRow":
        return ["\t".join(" ".join(_blocks(cell, deep + 1)).replace("\n", " ") for cell in children)]
    found: list[str] = []
    line = ""
    for child in children:
        if child.get("type") in INLINE:
            line += INLINE[child["type"]](child, as_dict(child.get("attrs")))
            continue
        found += [line] if line else []
        line = ""
        found += _blocks(child, deep + 1)
    found += [line] if line else []
    if kind == "taskItem" and found:  # [] in Jira's editor
        found[0] = f"[{'x' if attrs.get('state') == 'DONE' else ' '}] {found[0]}"
    return found


def text_from_adf(doc: Any) -> str:
    """ADF as plain text: blocks at blank lines, a table's rows with a tab between the cells, an action item with its box,
    a date as its day, a mention, an emoji or a card by its text; a string stays as it is. Nothing somebody wrote is left
    out (audit of 24. 12. 2026: action items, decisions and dates were)."""
    if isinstance(doc, str):
        return doc
    return "\n\n".join(_blocks(doc)) if isinstance(doc, dict) else ""
