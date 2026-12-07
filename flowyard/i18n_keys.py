# SPDX-License-Identifier: AGPL-3.0-or-later
"""N_() marks a string as a translation key without translating it.

Code that returns a key to be translated later (in the reader's language) wraps the
literal in N_(), so the dictionary tests find every key. It lives in its own tiny module
so low-level modules can use it without importing the translation machinery."""


def N_(key: str) -> str:  # noqa: N802 - the conventional gettext name
    return key


def Nn_(key: str) -> str:  # noqa: N802 - as N_
    """Marks a key of a text with a count: the dictionaries hold it in each plural form
    ("<key>_one", "<key>_few", "<key>_other"), as for translate_plural."""
    return key
