# SPDX-License-Identifier: AGPL-3.0-or-later
"""The translation files stay in step with the code.

Keys are collected from Python (calls of translate, translate_with, translate_plural, N_)
with the ast module and from templates (calls of _ and _n) with Jinja's own lexer."""
import ast
import json
import re
import string
from collections import Counter
from pathlib import Path

import jinja2
import pytest

from flowyard import i18n

pytestmark = pytest.mark.guard

PACKAGE = Path(i18n.__file__).resolve().parent
TRANSLATIONS = PACKAGE / "translations"
PY_SINGLE = {"translate", "translate_with", "N_", "_"}
PY_PLURAL = {"translate_plural", "_n", "Nn_"}
PLURAL_SUFFIX = re.compile(r"_(zero|one|two|few|many|other)$")  # the CLDR plural categories


def load(code):
    return json.loads((TRANSLATIONS / f"{code}.json").read_text(encoding="utf-8"))


def _call_name(func):
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def keys_in_python():
    single, plural = set(), set()
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) \
                    and isinstance(node.args[0].value, str):
                name = _call_name(node.func)
                if name in PY_SINGLE:
                    single.add(node.args[0].value)
                elif name in PY_PLURAL:
                    plural.add(node.args[0].value)
    return single, plural


def keys_in_templates():
    single, plural = set(), set()
    templates = PACKAGE / "templates"
    env = jinja2.Environment()
    for path in templates.rglob("*.html") if templates.exists() else []:
        tokens = [(t[1], t[2]) for t in env.lex(path.read_text(encoding="utf-8")) if t[1] != "whitespace"]
        for i in range(len(tokens) - 2):
            (kind, value), (_, value2), (kind3, value3) = tokens[i], tokens[i + 1], tokens[i + 2]
            if kind == "name" and value in ("_", "_n") and value2 == "(" and kind3 == "string":
                text = ast.literal_eval(value3)
                (plural if value == "_n" else single).add(text)
    return single, plural


def used_keys():
    s1, p1 = keys_in_python()
    s2, p2 = keys_in_templates()
    return s1 | s2, p1 | p2


def expand(single, plural, tags):
    return set(single) | {f"{unit}_{tag}" for unit in plural for tag in tags}


def placeholders(text):
    """The {names} in a text; None for a text that cannot be formatted at all (a stray brace)."""
    try:
        return {name for _, name, _, _ in string.Formatter().parse(text) if name}
    except ValueError:
        return None


def placeholders_named(text):
    """False if a placeholder of the text (or of a format spec in it) has no name, or a number
    for one; a text that cannot be parsed is left to wrong_placeholders."""
    try:
        fields = list(string.Formatter().parse(text))
    except ValueError:
        return True
    for _, field, spec, _ in fields:
        if field is None:
            continue
        name = re.match(r"[^.\[]*", field).group()  # "user" of "user.name" and "user[0]"
        if not name or name.isdigit() or not placeholders_named(spec or ""):
            return False
    return True


def test_used_keys_exist_in_english():
    single, plural = used_keys()
    missing = expand(single, plural, i18n.PLURAL_TAGS["en"]) - set(load("en"))
    assert missing == set()


def test_english_has_no_unused_keys():
    single, plural = used_keys()
    unused = set(load("en")) - expand(single, plural, i18n.PLURAL_TAGS["en"])
    assert unused == set()


def test_english_values_are_the_keys():
    wrong = {k: v for k, v in load("en").items() if not PLURAL_SUFFIX.search(k) and v != k.split("#", 1)[0]}
    assert wrong == {}


def test_czech_is_complete():
    """Only Czech must be complete (for 0.1); another language may be partial and fall back to English."""
    single, plural = used_keys()
    missing = expand(single, plural, i18n.PLURAL_TAGS["cs"]) - {k for k, v in load("cs").items() if v.strip()}
    assert missing == set()


# Every language file is checked, not only Czech: a new language is one new file. The checks
# take the folder, so the tests at the end can point them at broken files of their own.

def language_files(folder=TRANSLATIONS):
    """{language code: path} for every file, English included; codes as flowyard.i18n reads them."""
    return {path.stem.lower(): path for path in sorted(folder.glob("*.json"))}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def english_of(folder):
    return read(language_files(folder)[i18n.SOURCE_LANGUAGE])


def translation_tables(folder):
    """{code: table} for every translation, English (the source) left out."""
    return {code: read(path) for code, path in language_files(folder).items() if code != i18n.SOURCE_LANGUAGE}


def translated(table):
    """The entries that have a text; an empty value is a missing translation (Weblate writes it as "")."""
    return {key: text for key, text in table.items() if isinstance(text, str) and text.strip()}


def keys_written_twice(path):
    twice = []

    def collect(pairs):
        twice.extend(key for key, times in Counter(key for key, _ in pairs).items() if times > 1)
        return dict(pairs)

    json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=collect)
    return sorted(twice)


def duplicate_keys(folder=TRANSLATIONS):
    """{code: keys written twice}; json.loads alone would silently keep the last one."""
    found = {code: keys_written_twice(path) for code, path in language_files(folder).items()}
    return {code: keys for code, keys in found.items() if keys}


def keys_outside_english(folder=TRANSLATIONS):
    """{code: keys of a translation that en.json does not have}. A plural form counts as known
    when English has the same text with a count (Weblate may write forms English does not need)."""
    english = english_of(folder)
    plural_units = {PLURAL_SUFFIX.sub("", key) for key in english if PLURAL_SUFFIX.search(key)}

    def known(key):
        return key in english or (PLURAL_SUFFIX.search(key) and PLURAL_SUFFIX.sub("", key) in plural_units)

    found = {code: {key for key in table if not known(key)} for code, table in translation_tables(folder).items()}
    return {code: keys for code, keys in found.items() if keys}


def missing_plural_forms(folder=TRANSLATIONS):
    """{code: forms missing from a plural unit that is translated at all}. A language without
    PLURAL_TAGS is reported by languages_without_plural_rule."""
    found = {}
    for code, path in language_files(folder).items():
        done = set(translated(read(path)))
        units = {PLURAL_SUFFIX.sub("", key) for key in done if PLURAL_SUFFIX.search(key)}
        found[code] = {f"{unit}_{tag}" for unit in units for tag in i18n.PLURAL_TAGS.get(code, ())} - done
    return {code: keys for code, keys in found.items() if keys}


def wrong_placeholders(folder=TRANSLATIONS):
    """{code: keys whose translation has other placeholders than the English text}. A plural
    form English does not have (few, many) is compared with the English "other"."""
    english = english_of(folder)
    found = {}
    for code, table in translation_tables(folder).items():
        found[code] = set()
        for key, text in translated(table).items():
            source = english.get(key) or english.get(PLURAL_SUFFIX.sub("", key) + "_other", key)
            if placeholders(text) != placeholders(source):
                found[code].add(key)
    return {code: keys for code, keys in found.items() if keys}


def unnamed_placeholders(folder=TRANSLATIONS):
    """{code: keys whose text has a placeholder without a name - "{}", "{0}", also inside a
    format spec. Texts are filled by name only (str.format(**values)), so such a text raises
    IndexError and i18n quietly shows the English one. English is checked too."""
    found = {code: {key for key, text in translated(read(path)).items() if not placeholders_named(text)}
             for code, path in language_files(folder).items()}
    return {code: keys for code, keys in found.items() if keys}


def languages_without_plural_rule(folder=TRANSLATIONS):
    """Languages missing from PLURAL_RULES or PLURAL_TAGS (i18n would silently use one/other)."""
    return {code for code in language_files(folder)
            if code not in i18n.PLURAL_RULES or code not in i18n.PLURAL_TAGS}


def test_translation_files_have_no_duplicate_keys():
    assert duplicate_keys() == {}


def test_translations_have_no_keys_outside_english():
    assert keys_outside_english() == {}


def test_plural_units_have_all_forms():
    assert missing_plural_forms() == {}


def test_placeholders_match():
    assert wrong_placeholders() == {}


def test_every_language_has_a_plural_rule():
    assert languages_without_plural_rule() == set()


def test_placeholders_have_names():
    assert unnamed_placeholders() == {}


# The checks themselves: each must catch its fault in a third language (or in en.json).

SAMPLE_ENGLISH = {"Sign in": "Sign in", "Hello {name}": "Hello {name}",
                  "{count} item_one": "{count} item", "{count} item_other": "{count} items"}
SAMPLE_CZECH = {"Sign in": "[cs] Sign in", "Hello {name}": "[cs] Hello {name}",
                "{count} item_one": "[cs] {count} item", "{count} item_few": "[cs] {count} items",
                "{count} item_other": "[cs] {count} items"}


def write(folder, code, content):
    text = content if isinstance(content, str) else json.dumps(content)
    (folder / f"{code}.json").write_text(text, encoding="utf-8")


@pytest.fixture
def folder(tmp_path):
    """A translations folder of its own, with a sound en.json and cs.json."""
    write(tmp_path, "en", SAMPLE_ENGLISH)
    write(tmp_path, "cs", SAMPLE_CZECH)
    return tmp_path


@pytest.fixture
def german(monkeypatch):
    """German with its plural rule, so that only the planted fault can be found."""
    monkeypatch.setitem(i18n.PLURAL_TAGS, "de", ("one", "other"))
    monkeypatch.setitem(i18n.PLURAL_RULES, "de", i18n.PLURAL_RULES["en"])


def test_sample_folder_is_sound(folder, german):
    assert duplicate_keys(folder) == {} and keys_outside_english(folder) == {}
    assert missing_plural_forms(folder) == {} and wrong_placeholders(folder) == {}
    assert languages_without_plural_rule(folder) == set() and unnamed_placeholders(folder) == {}


@pytest.mark.parametrize("code", ["en", "de"])
def test_check_catches_a_duplicate_key(folder, german, code):
    write(folder, code, '{"Sign in": "Sign in", "Hello {name}": "Hello {name}", "Sign in": "Sign in"}')
    assert duplicate_keys(folder) == {code: ["Sign in"]}


@pytest.mark.parametrize("key", ["Not in English", "Sign in_one"])
def test_check_catches_a_key_outside_english(folder, german, key):
    write(folder, "de", {"Sign in": "[de] Sign in", key: "[de] text"})
    assert keys_outside_english(folder) == {"de": {key}}


@pytest.mark.parametrize("forms", [{"{count} item_one": "[de] {count} item"},
                                   {"{count} item_one": "[de] {count} item", "{count} item_other": ""}],
                         ids=["form-left-out", "form-empty"])
def test_check_catches_a_missing_plural_form(folder, german, forms):
    write(folder, "de", forms)
    assert missing_plural_forms(folder) == {"de": {"{count} item_other"}}


@pytest.mark.parametrize("text", ["[de] Hello {nmae}", "[de] Hello", "[de] Hello {name"])
def test_check_catches_a_wrong_placeholder(folder, german, text):
    write(folder, "de", {"Hello {name}": text, "{count} item_one": "[de] {count} item",
                         "{count} item_other": "[de] {count} items"})
    assert wrong_placeholders(folder) == {"de": {"Hello {name}"}}


def test_check_compares_plural_forms_with_english_other(folder, german):
    write(folder, "cs", {**SAMPLE_CZECH, "{count} item_few": "[cs] items"})
    assert wrong_placeholders(folder) == {"cs": {"{count} item_few"}}


@pytest.mark.parametrize(("code", "table", "key"), [
    ("en", {**SAMPLE_ENGLISH, "Hello {}": "Hello {}"}, "Hello {}"),
    ("en", {**SAMPLE_ENGLISH, "Hello {0}": "Hello {0}"}, "Hello {0}"),
    ("de", {"Sign in": "[de] Sign in {}"}, "Sign in"),  # English has none either, so they "match"
    ("de", {"Hello {name}": "[de] Hello {name} {0.real}"}, "Hello {name}"),
    ("de", {"Hello {name}": "[de] Hello {name:{}}"}, "Hello {name}"),
], ids=["en-empty", "en-number", "de-empty", "de-number-attribute", "de-in-format-spec"])
def test_check_catches_an_unnamed_placeholder(folder, german, code, table, key):
    write(folder, code, table)
    assert unnamed_placeholders(folder) == {code: {key}}


@pytest.mark.parametrize("known_to", ["neither", "PLURAL_RULES", "PLURAL_TAGS"])
def test_check_catches_a_language_without_plural_rule(folder, monkeypatch, known_to):
    if known_to != "neither":
        monkeypatch.setitem(getattr(i18n, known_to), "de",
                            i18n.PLURAL_RULES["en"] if known_to == "PLURAL_RULES" else ("one", "other"))
    write(folder, "de", {"Sign in": "[de] Sign in"})
    assert languages_without_plural_rule(folder) == {"de"}


def test_checks_accept_a_partial_language(folder, german):
    """Only Czech must be complete: another language may leave keys out, or empty (as Weblate writes them)."""
    write(folder, "de", {"Sign in": "[de] Sign in", "Hello {name}": "",
                         "{count} item_one": "", "{count} item_other": ""})
    assert duplicate_keys(folder) == {} and keys_outside_english(folder) == {}
    assert missing_plural_forms(folder) == {} and wrong_placeholders(folder) == {}
    assert unnamed_placeholders(folder) == {}
