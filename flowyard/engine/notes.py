# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sticky notes of a workflow (plan 62; the owner, 8. 12.): part of its content, as packages are. A note is
{"id", "text"} and either stuck to a step's side ({"step", "side"}) or free at a place ({"position": [x, y]}).
check() gives the problems of their shape, as packages.check does; a run never reads them."""
from __future__ import annotations

from typing import Any

from ..i18n_keys import N_
from ..text_keys import LINE_BREAKS, has_control_characters

MAX_NOTES, MAX_TEXT, MAX_ID = 200, 1000, 64
SIDES = ("top", "right", "bottom", "left")
BAD_NOTES = N_("The notes are a list of at most 200, each with an id of its own and a text.")
BAD_NOTE_TEXT = N_("A note has at most 1000 characters, without control characters.")
BAD_NOTE_PLACE = N_("A note is stuck to a step's side (top, right, bottom, left) or lies at a place.")
NOTE_OF_NO_STEP = N_("A note is stuck to a step this workflow does not have.")
SENTENCES = (BAD_NOTES, BAD_NOTE_TEXT, BAD_NOTE_PLACE, NOTE_OF_NO_STEP)


def listed(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """The notes that are objects (none when the definition has no list of them)."""
    found = definition.get("notes", [])
    return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _placed(note: dict[str, Any]) -> bool:
    stuck, free = "step" in note or "side" in note, "position" in note
    if stuck == free:
        return False
    if stuck:
        return isinstance(note.get("step"), str) and note.get("side") in SIDES
    position = note["position"]
    return isinstance(position, list) and len(position) == 2 and all(_number(one) for one in position)


def check(definition: dict[str, Any]) -> list[tuple[str | None, str | None, str]]:
    """(step id, field, sentence) of each problem of the definition's notes (flowyard.definitions): one sentence for
    the list, then the first problem of each note."""
    raw = definition.get("notes", [])
    if not isinstance(raw, list) or len(raw) > MAX_NOTES or len(listed(definition)) != len(raw):
        return [(None, None, BAD_NOTES)]
    ids = [one.get("id") for one in raw]
    if any(not (isinstance(one, str) and 0 < len(one) <= MAX_ID) for one in ids) or len(set(ids)) != len(ids):
        return [(None, None, BAD_NOTES)]
    steps = {node.get("id") for node in definition.get("nodes", []) if isinstance(node, dict)}
    found: list[tuple[str | None, str | None, str]] = []
    for note in raw:
        text = note.get("text")
        if not isinstance(text, str) or len(text) > MAX_TEXT or has_control_characters(text, allowed=LINE_BREAKS):
            found.append((None, None, BAD_NOTE_TEXT))
        elif not _placed(note):
            found.append((None, None, BAD_NOTE_PLACE))
        elif "step" in note and note["step"] not in steps:
            found.append((note["step"], None, NOTE_OF_NO_STEP))
    return found
