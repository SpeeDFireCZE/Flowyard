# SPDX-License-Identifier: AGPL-3.0-or-later
"""Folded keys of names, for sorting and searching regardless of case and diacritics.

Projects, workflows and tags store fold(name) next to the name (the name_key columns), and
lists sort by that key, then by the name, then by id; a search folds the query the same way,
so "creme" finds "Crème". One rule for every interface language, no collation library
(decision R7 of the workflows and projects design): both databases compare the stored keys by
code point (see models.base.code_point_string), so they sort them alike.

Also here: the check for characters that no name may hold."""
from __future__ import annotations

import unicodedata
from collections.abc import Collection

# What a text of more than one line (a description) may hold that a name may not.
LINE_BREAKS = frozenset("\t\n\r")


def has_control_characters(text: str, *, allowed: Collection[str] = ()) -> bool:
    """Tabs, new lines, NUL... (C0, DEL and C1, U+0080-U+009F) never belong in an address or a name
    (PostgreSQL even refuses NUL); `allowed` lets some of them through (LINE_BREAKS for a description)."""
    return any((ord(ch) < 32 or 127 <= ord(ch) <= 159) and ch not in allowed for ch in text)


def without_control_characters(text: str, *, allowed: Collection[str] = ()) -> str:
    """`text` without the characters has_control_characters finds (but `allowed`)."""
    return "".join(ch for ch in text if ch in allowed or not has_control_characters(ch))


def one_line_break(text: str) -> str:
    """`text` with every line break as one new line: a browser counts a line break in a
    <textarea maxlength> as one character but sends it as CRLF, so a description is checked and
    stored after this."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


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
