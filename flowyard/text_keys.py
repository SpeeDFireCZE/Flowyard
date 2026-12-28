# SPDX-License-Identifier: AGPL-3.0-or-later
"""Folded keys of names, for sorting and searching regardless of case and diacritics.

Projects, workflows and tags store fold(name) next to the name (the name_key columns), and
lists sort by that key, then by the name, then by id; a search folds the query the same way,
so "creme" finds "Crème". One rule for every interface language, no collation library
(decision R7 of the workflows and projects design): both databases compare the stored keys by
code point (see models.base.code_point_string), so they sort them alike.

Also here: the check for characters that no name may hold, and how a page shows what a stranger wrote."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Container, Iterable
from typing import Any

# What a text of more than one line (a description) may hold that a name may not.
LINE_BREAKS = frozenset("\t\n\r")


def has_control_characters(text: str, *, allowed: Collection[str] = ()) -> bool:
    """Tabs, new lines, NUL... (C0, DEL and C1, U+0080-U+009F) never belong in an address or a name
    (PostgreSQL even refuses NUL); `allowed` lets some of them through (LINE_BREAKS for a description)."""
    return any((ord(ch) < 32 or 127 <= ord(ch) <= 159) and ch not in allowed for ch in text)


def without_control_characters(text: str, *, allowed: Collection[str] = ()) -> str:
    """`text` without the characters has_control_characters finds (but `allowed`)."""
    return "".join(ch for ch in text if ch in allowed or not has_control_characters(ch))


# What turns the direction of a text or what nobody sees; what joins the parts of an emoji or of letters of other scripts
# stays. The editor writes them the same way (frontend/src/run/seen.js).
_HIDDEN = re.compile("[\u00ad\u061c\u200b\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff]"
                     "|(?<![^\x00-\x7f])[\u200c\u200d]|[\u200c\u200d](?![^\x00-\x7f])")


def seen(text: Any) -> str:
    """What came from a stranger, as a person is to read it: a name with a mark of direction at its end turned the amount
    after it round, on the page where somebody approves it (audit of 24. 12. 2026). Such signs are written out."""
    return _HIDDEN.sub(lambda one: f"‹U+{ord(one[0]):04X}›", str(text)) if text else ""


def one_line_break(text: str) -> str:
    """`text` with every line break as one new line: a browser counts a line break in a
    <textarea maxlength> as one character but sends it as CRLF, so a description is checked and
    stored after this."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def folded_path(value: Any) -> str:
    """A webhook's or a form's path as it is stored and matched."""
    return value.strip().strip("/").lower() if isinstance(value, str) else ""


def free_path(path: str, taken: Container[str], longest: int) -> str:
    """`path`, or the first of path-2, path-3… that `taken`, which holds them folded, does not have; `longest`: how many
    characters it may have."""
    free, number = path, 1
    while folded_path(free) in taken:
        number += 1
        free = f"{path[:longest - len(str(number)) - 1]}-{number}"
    return free


def fold(text: str) -> str:
    """`text` without case, without the diacritics of Latin letters and with runs of white space
    as one space, trimmed. NFKD first, so compatibility forms become plain letters ("ﬁ" is
    "fi", a full-width "Ｍ" is "M"). Marks on letters of other scripts stay: there they are
    often part of the letter (the dakuten of "ガ", the virama of Devanagari)."""
    kept = []
    latin = False
    for char in unicodedata.normalize("NFKD", text):
        if unicodedata.category(char) == "Mn":
            if latin:
                continue
        else:
            latin = unicodedata.name(char, "").startswith("LATIN ")
        kept.append(char)
    folded = unicodedata.normalize("NFC", "".join(kept).casefold())
    return " ".join(folded.split())


def by_name(rows: Iterable[Any]) -> list[Any]:
    """Rows with a `name` and an `id`, by the folded name (in Python: the names sort differently on the two databases)."""
    return sorted(rows, key=lambda row: (fold(row.name), row.name, row.id))
