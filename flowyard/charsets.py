# SPDX-License-Identifier: AGPL-3.0-or-later
"""The encodings a text from outside may name: a form, a call, a mail, the answer of a called server. Python knows
others besides those texts are written in: punycode takes time by the square of the text, in one call that holds the
whole server (minutes for 250 KB), idna and undefined raise what nobody expects."""
from __future__ import annotations

import codecs
import encodings
import pkgutil
from encodings.aliases import aliases

# What Python may be asked for: it keeps each name it does not know for ever, and the names are a stranger's (60 KB of a
# request's header at a time; audit of 24. 12. 2026).
_NAMES = frozenset(aliases) | {one.name for one in pkgutil.iter_modules(encodings.__path__)}
_LONGEST = max(map(len, _NAMES))
NOT_OF_TEXT = frozenset({"punycode", "idna", "undefined", "unicode-escape", "raw-unicode-escape", "charmap",
                         "base64", "bz2", "hex", "quopri", "rot-13", "uu", "zlib"})  # by Python's names


def known(named: str | bytes) -> str | None:
    """Python's name of the encoding; None for one it does not know."""
    text = (named.decode("latin-1") if isinstance(named, bytes) else named).strip().lower()
    name = encodings.normalize_encoding(text) if text.isascii() and len(text) <= _LONGEST else ""
    try:
        return codecs.lookup(name).name if name in _NAMES else None
    except LookupError:  # another system's (mbcs), or a module of the package that is no encoding (aliases)
        return None


def of_text(named: str | bytes) -> str | None:
    """Python's name of the encoding when texts are written in it; None for any other."""
    name = known(named)
    return name if name not in NOT_OF_TEXT else None
