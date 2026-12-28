# SPDX-License-Identifier: AGPL-3.0-or-later
"""A regular expression of JavaScript, as a condition here reads it (engine/patterns.py): /foo/i is (?i)foo, and what the two
write alike and mean otherwise is written out."""
from __future__ import annotations

import re

from ..engine.patterns import MAX_PATTERN
from ..i18n_keys import N_
from .made import Said
from .texts import MARK, marked

GIVEN = N_("From n8n: a regular expression that comes from an expression is read as Python has it: check what it holds.")

_WITH_FLAGS = re.compile(r"/(.+)/([dgimsuvy]{0,8})", re.DOTALL)
_ESCAPE = r"\\k<\w+>|\\u\{[0-9A-Fa-f]{1,6}\}|\\[pP]\{[^}]*\}|\\."
_PIECE = re.compile(rf"(?P<escape>{_ESCAPE})|\[(?P<negated>\^?)(?P<set>(?:\\.|[^\]\\])*)(?P<closed>\]|\\?\Z)|\{{[0-9]+(?:,[0-9]*)?\}}|[{{$^.]", re.DOTALL)
_IN_A_SET = re.compile(rf"-?\\[WD]-?|{_ESCAPE}|[\[^]", re.DOTALL)
# letters, digits and the ends of a word are those of English there
_ENGLISH = {r"\w": "[A-Za-z0-9_]", r"\W": "[^A-Za-z0-9_]", r"\d": "[0-9]", r"\D": "[^0-9]", r"\b": r"(?a:\b)", r"\B": r"(?a:\B)"}
_MEANT = "bBdDfnrsStvwWxu0123456789"  # after a backslash; any other letter is itself there


def _escaped(sign: str, unicode: bool) -> str:
    if sign.startswith(r"\k<"):
        return f"(?P={sign[3:-1]})"
    if unicode and sign.startswith(r"\u{") and int(sign[3:-1], 16) <= 0x10FFFF:
        return re.escape(chr(int(sign[3:-1], 16)))
    if sign[1].isascii() and sign[1].isalpha() and sign[1] not in _MEANT and not (unicode and sign[1] in "pP"):
        return sign[1:]
    return sign


def _set(negated: str, inside: str, unicode: bool) -> str:
    others: list[str] = []  # all but the English letters, all but the digits: a set of their own beside the rest

    def as_here(one: re.Match[str]) -> str:
        sign, alone = one[0], one[0].strip("-")
        if alone in (r"\W", r"\D"):
            others.append(_ENGLISH[alone])
            return r"\-" if sign != alone else ""
        if sign in (r"\w", r"\d"):
            return _ENGLISH[sign][1:-1]
        return "\\" + sign if sign in "[^" else _escaped(sign, unicode)

    rest = _IN_A_SET.sub(as_here, inside)
    if others:
        any_of = "|".join([*others, f"[{rest}]"] if rest else others)
        return f"(?:(?!{any_of})(?s:.))" if negated else f"(?:{any_of})"
    if not rest:
        return "(?s:.)" if negated else "(?!)"
    return f"[{negated}{rest}]"


def as_here(text: str, said: Said, *, any_case: bool = False) -> str:
    plain, back = marked(text)
    if MARK.search(plain):
        said.say(GIVEN)
    if len(plain) > MAX_PATTERN:  # it is refused when it runs
        return text
    found = _WITH_FLAGS.fullmatch(plain)
    source, flags = (found[1], found[2]) if found else (plain, "")
    unicode = "u" in flags or "v" in flags
    signs = {"{": r"\{", "$": r"\Z"}  # an end is the end, with no line break before it
    if "m" in flags:  # a line ends at \r too
        signs |= {"^": r"(?<![^\r\n])", "$": r"(?![^\r\n])"} | ({} if "s" in flags else {".": r"[^\r\n]"})

    def piece(one: re.Match[str]) -> str:
        if one["set"] is not None:
            return _set(one["negated"], one["set"], unicode) if one["closed"] == "]" else one[0]  # refused there too, when it runs
        if one["escape"]:
            return _ENGLISH.get(one[0]) or _escaped(one[0], unicode)
        return signs.get(one[0], one[0])

    made = _PIECE.sub(piece, source)
    if "y" in flags:  # from the beginning alone
        made = rf"\A(?:{made})"
    kept = "".join(flag for flag in "is" if flag in flags or any_case and flag == "i")
    return back(f"(?{kept}){made}" if kept else made)
