# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope (same author).
"""Translations of the user interface.

English is the source: a key in the code is the English sentence itself ("Sign in"),
en.json is the template a translation tool starts from, and cs.json (and any later
<code>.json) is a translation. The format is i18next JSON v4, so the files work with
Weblate. A text with a count is one key per plural form: "{count} workflow_one",
"{count} workflow_few", "{count} workflow_other". A key may carry a note after '#'
("Name#person") to tell two meanings apart; the note of a known key is never shown.
A text that is not a key (a value from data) comes back whole, "#" included.

Which language a request uses is decided by the web layer (the user's choice, otherwise
the instance's default, otherwise English) and set with `language()`. Only the pages before there is
a database to ask (the outage page, the choice of the database) follow the browser's Accept-Language
(`best_language()`).
The log file is always English and never goes through this module."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

log = logging.getLogger("flowyard.i18n")

TRANSLATIONS_DIR = Path(__file__).resolve().parent / "translations"
SOURCE_LANGUAGE = "en"
# The language used when a translation is missing: English, the source.
FALLBACK_LANGUAGE = "en"


def _one_other(count: int) -> str:
    return "one" if count == 1 else "other"


def _czech(count: int) -> str:
    return "one" if count == 1 else "few" if 2 <= count <= 4 else "other"


# The CLDR plural forms a translator is asked for (i18next v4), and the rule picking one
# for a whole number. A new language needs both.
PLURAL_RULES = {"cs": _czech, "en": _one_other}
PLURAL_TAGS: dict[str, tuple[str, ...]] = {"cs": ("one", "few", "other"), "en": ("one", "other")}
# What stands before the tenths of a number, where it is no point.
DECIMAL_SIGN = {"cs": ","}

# What a language calls itself: whoever is choosing a language does not read the current one.
LANGUAGE_NAMES = {
    "cs": "Čeština", "en": "English", "sk": "Slovenčina", "de": "Deutsch", "pl": "Polski",
    "es": "Español", "fr": "Français", "it": "Italiano", "nl": "Nederlands", "pt": "Português",
    "uk": "Українська", "hu": "Magyar",
}


def _load(path: Path) -> dict[str, str]:
    """One translation file. A broken file disables that language, never the application.
    An empty value is a missing translation (Weblate writes untranslated keys as "")."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        log.error("translation %s cannot be read: %s", path.name, error)
        return {}
    if not isinstance(data, dict):
        log.error("translation %s is not a dictionary", path.name)
        return {}
    return {key: value for key, value in data.items()
            if isinstance(key, str) and isinstance(value, str) and value.strip()}


def _load_folder(folder: Path) -> dict[str, dict[str, str]]:
    languages = {}
    for path in sorted(folder.glob("*.json")):
        table = _load(path)
        if table or path.stem == SOURCE_LANGUAGE:
            languages[path.stem.lower()] = table
    return languages


# language code -> {key: text}; the source language included.
TRANSLATIONS: dict[str, dict[str, str]] = _load_folder(TRANSLATIONS_DIR)

LANGUAGES: dict[str, str] = {code: LANGUAGE_NAMES.get(code, code.upper())
                             for code in sorted({SOURCE_LANGUAGE, *TRANSLATIONS})}

# The language of the request being handled. A ContextVar, because requests run
# concurrently: one request's language must not leak into another's.
_LANGUAGE: ContextVar[str | None] = ContextVar("flowyard_language", default=None)


def current_language() -> str:
    code = _LANGUAGE.get()
    return code if code in LANGUAGES else FALLBACK_LANGUAGE


@contextmanager
def language(code: str) -> Iterator[None]:
    """Use this language for everything translated inside the block."""
    token = _LANGUAGE.set(code)
    try:
        yield
    finally:
        _LANGUAGE.reset(token)


# Accept-Language: longer headers are refused unread; tags and weights as RFC 9110 has them.
MAX_ACCEPT_LANGUAGE = 1000
_LANGUAGE_TAG = re.compile(r"[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8})*")
_WEIGHT = re.compile(r"q=(0(\.[0-9]{0,3})?|1(\.0{0,3})?)", re.IGNORECASE)


def _weighted_language(entry: str) -> tuple[str, float] | None:
    """One entry of Accept-Language ("cs-CZ;q=0.9") as (primary subtag, weight); None for
    an entry that cannot be read."""
    tag, *parameters = (part.strip() for part in entry.split(";"))
    if not _LANGUAGE_TAG.fullmatch(tag):
        return None  # "*" too: any language is no choice of one
    weight = 1.0
    for parameter in parameters:
        match = _WEIGHT.fullmatch(parameter)
        if match is None:
            return None
        weight = float(match.group(1))
    return tag.split("-", 1)[0].lower(), weight


def best_language(header: str | None) -> str | None:
    """The language of the interface a browser asks for in its Accept-Language header: the
    one with the highest weight among LANGUAGES ("cs-CZ" counts as "cs"), the earlier one of
    equal weights. None when it names none of them (q=0 refuses a language)."""
    if not header or len(header) > MAX_ACCEPT_LANGUAGE:
        return None
    best, best_weight = None, 0.0
    for entry in header.split(","):
        found = _weighted_language(entry)
        if found is not None and found[0] in LANGUAGES and found[1] > best_weight:
            best, best_weight = found
    return best


def _source_text(key: str) -> str:
    """The English text of a key: its value without a note, or the key itself if unknown."""
    source = TRANSLATIONS.get(SOURCE_LANGUAGE, {})
    if key in source:
        return source[key].split("#", 1)[0] if "#" in key else source[key]
    return key


def translate(key: str, language: str | None = None) -> str:
    code = language or current_language()
    if code != SOURCE_LANGUAGE:
        table = TRANSLATIONS.get(code, {})
        if key in table:
            return table[key]
    return _source_text(key)


def _format(text: str, fallback: str, values: dict[str, Any]) -> str:
    """Fill {placeholders}; a translation with wrong placeholders falls back to English."""
    for candidate in (text, fallback):
        try:
            return candidate.format_map(values)
        except (KeyError, IndexError, ValueError):
            continue
    return fallback


class _Values(dict):
    """The values of a sentence; those that are keys themselves are put into its language as they are asked for."""

    def __init__(self, language: str | None, values: dict[str, Any]) -> None:
        super().__init__(values)
        self.language = language

    def __getitem__(self, name: str) -> Any:
        value = super().__getitem__(name)
        if not isinstance(value, str) or not name.endswith(("_label", "_said")):
            return value
        if name.endswith("_label"):
            return translate(value, self.language)
        others = _Values(self.language, {one: self.get(one) for one in self if one != name})
        return _format(translate(value, self.language), _source_text(value), others)


def translate_with(key: str, language: str | None = None, /, **values: Any) -> str:
    """The text of `key` with its values, two of which are keys themselves, put into the same language: one named *_label
    (a step's label of a parameter kept with a run's error), and one named *_said, a sentence filled from the same values
    (why a call failed), which may hold another."""
    return _format(translate(key, language), _source_text(key), _Values(language, values))


def plural_tag(language: str, n: Any) -> str:
    try:
        count = abs(int(n or 0))
    except (TypeError, ValueError):
        count = 0
    return PLURAL_RULES.get(language, _one_other)(count)


def decimal(number: float) -> str:
    """A number with one place after the point, or after the comma where people write one."""
    return f"{number:.1f}".replace(".", DECIMAL_SIGN.get(current_language(), "."))


def translate_plural(key: str, n: Any, language: str | None = None, /, **values: Any) -> str:
    """A text with a count in the right form; `{count}` is the number."""
    code = language or current_language()
    values = {"count": n, **values}
    english = TRANSLATIONS.get(SOURCE_LANGUAGE, {}).get(f"{key}_{plural_tag(SOURCE_LANGUAGE, n)}", key)
    table = TRANSLATIONS.get(code, {}) if code != SOURCE_LANGUAGE else {}
    text = table.get(f"{key}_{plural_tag(code, n)}", english)
    return _format(text, english, values)


def register(env: Any) -> None:
    """Make _() and _n() and the language list available in Jinja templates."""
    env.globals["_"] = lambda key, **values: translate_with(key, None, **values)
    env.globals["_n"] = lambda key, n, **values: translate_plural(key, n, None, **values)
    env.globals["ui_languages"] = LANGUAGES
    env.globals["current_language"] = current_language
