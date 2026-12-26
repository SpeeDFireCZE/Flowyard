# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mailbox's folders (plan 67): Email received's folder read and the one mail is moved to."""
from __future__ import annotations

import base64
import re
from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from ..nodes.services import imapconnect, words
from . import loader

NO_LIST = N_("The mailbox did not list its folders: {detail}")
# each looks at a letter once: a pattern that begins anew at every "(" of a long line stopped the whole server for it
# (Python's re lets nobody else work meanwhile; audit of 24. 12. 2026)
LISTED = re.compile(rb'\((?P<flags>[^)]*)\) (?:"(?:[^"\\]|\\.)*"|NIL) (?P<name>"(?:[^"\\]|\\.)*"|\S+)$')  # from the start
CODED = re.compile(r"&([A-Za-z0-9+,]*)-")
NO_FOLDER = (b"\\noselect", b"\\nonexistent")  # flags have no case
MOST_LISTED = 2**20  # bytes of the whole list
LONGEST_NAME = 2**16


def _decoded(name: bytes) -> str:
    """A folder's name as IMAP gives it (modified UTF-7, RFC 3501 5.1.3), as people read it."""
    text = name.decode("ascii", "replace")
    if text.startswith('"'):
        text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\")

    def plain(found: re.Match[str]) -> str:
        inner = found.group(1)
        if not inner:
            return "&"
        padded = inner.replace(",", "/") + "=" * (-len(inner) % 4)
        try:
            return base64.b64decode(padded, validate=True).decode("utf-16-be", "replace")
        except ValueError:  # not modified UTF-7 after all: as the server wrote it
            return found.group(0)

    return CODED.sub(plain, text)


def _opens(flags: bytes) -> bool:
    return not any(flag in NO_FOLDER for flag in flags.lower().split())


def _names(lines: list[Any]) -> list[str]:
    """The folders' names of a LIST's lines, sorted, each once; a name sent as a literal (a tuple of the line and the
    name) too; a folder that cannot be selected left out."""
    names = []
    for line in lines or []:
        if isinstance(line, tuple) and len(line) == 2 and isinstance(line[0], bytes):
            head, name = line[0], line[1]
            flags = re.match(rb"\((?P<flags>[^)]*)\)", head)
            if flags and _opens(flags.group("flags")) and isinstance(name, bytes):
                names.append(_decoded(name))
            continue
        found = LISTED.match(line if isinstance(line, bytes) else b"")
        if found and _opens(found.group("flags")):
            names.append(_decoded(found.group("name")))
    return sorted(set(names), key=str.casefold)


@loader("emailTrigger", "folder", "move_to")
def folders(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    budget = imapconnect.Budget(timeout, MOST_LISTED, LONGEST_NAME)
    with imapconnect.signed_in(values, allowed, timeout, budget) as client:
        try:
            status, lines = client.list()
        except imapconnect.BROKEN as error:
            raise StepFailed(NO_LIST, detail=words(str(error), values)) from None
    if status != "OK":
        raise StepFailed(NO_LIST, detail=status)
    return [{"value": name, "label": name} for name in _names(lines)]
