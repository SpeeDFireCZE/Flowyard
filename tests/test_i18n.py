# SPDX-License-Identifier: AGPL-3.0-or-later
"""Translation lookup, plural forms and the per-request language."""
import contextvars

import pytest

from flowyard import i18n


@pytest.fixture
def fake_dicts(monkeypatch):
    monkeypatch.setattr(i18n, "TRANSLATIONS", {
        "en": {"{count} workflow_one": "{count} workflow", "{count} workflow_other": "{count} workflows",
               "Only in English": "Only in English", "Name#person": "Name#person",
               "Hello {name}": "Hello {name}"},
        "cs": {"{count} workflow_one": "{count} workflow", "{count} workflow_few": "{count} workflowy",
               "{count} workflow_other": "{count} workflowů", "Name#person": "Jméno",
               "Hello {name}": "Ahoj {jmeno}"},
    })


def test_czech_plural_forms(fake_dicts):
    assert [i18n.translate_plural("{count} workflow", n, "cs") for n in (1, 3, 5)] == \
        ["1 workflow", "3 workflowy", "5 workflowů"]


def test_english_plural_forms(fake_dicts):
    assert [i18n.translate_plural("{count} workflow", n, "en") for n in (1, 2)] == ["1 workflow", "2 workflows"]


def test_czech_zero_is_other(fake_dicts):
    assert i18n.translate_plural("{count} workflow", 0, "cs") == "0 workflowů"


def test_missing_translation_falls_back_to_english(fake_dicts):
    assert i18n.translate("Only in English", "cs") == "Only in English"


def test_unknown_key_comes_back_unchanged(fake_dicts):
    assert i18n.translate("Not a key # at all", "cs") == "Not a key # at all"


def test_note_after_hash_is_dropped(fake_dicts):
    assert i18n.translate("Name#person", "en") == "Name"
    assert i18n.translate("Name#person", "cs") == "Jméno"


def test_unknown_language_uses_english(fake_dicts):
    assert i18n.translate_plural("{count} workflow", 2, "xx") == "2 workflows"


def test_broken_translation_placeholder_falls_back_to_english(fake_dicts):
    assert i18n.translate_with("Hello {name}", "cs", name="Ann") == "Hello Ann"


def test_language_context_is_per_context(fake_dicts):
    seen = {}

    def read(label, code):
        with i18n.language(code):
            seen[label] = i18n.current_language()

    contextvars.copy_context().run(read, "a", "cs")
    contextvars.copy_context().run(read, "b", "en")
    assert seen == {"a": "cs", "b": "en"}
    assert i18n.current_language() == "en"  # nothing leaked outside


def test_current_language_defaults_to_english():
    assert i18n.current_language() == "en"


def test_languages_listed_from_files():
    assert i18n.LANGUAGES == {"cs": "Čeština", "en": "English"}


def test_jinja_globals():
    from jinja2 import Environment

    env = Environment(autoescape=True)
    i18n.register(env)
    with i18n.language("cs"):
        text = env.from_string('{{ _("Password is too long.") }}').render()
    assert text == i18n.translate("Password is too long.", "cs")
    assert set(env.globals) >= {"_", "_n", "ui_languages", "current_language"}


@pytest.mark.parametrize(("header", "expected"), [
    ("cs-CZ,cs;q=0.9,en;q=0.8", "cs"),
    ("en;q=0.1, cs;q=0.9", "cs"),
    ("cs;q=0", None),
    ("de-DE", None),
    ("*", None),
    (";;;q=x", None),
    ("en", "en"),
    (None, None),
    ("cs" + ",x" * 600, None),
])
def test_best_language(header, expected):
    assert i18n.best_language(header) == expected


def test_best_language_keeps_the_earlier_of_equal_weights():
    assert i18n.best_language("en;q=0.5, cs;q=0.5") == "en"
    assert i18n.best_language("de, cs, en") == "cs"


def test_a_sentence_may_hold_a_sentence_that_holds_another():
    """A provider that may not be called: the page said "This address may not be called: {why_said}"."""
    from flowyard.net import guard
    from flowyard.net.client import MESSAGES

    said = {"why_said": MESSAGES["blocked"], "refused_said": guard.BLOCKED, "host": "db.corp.test", "reason_label": guard.PRIVATE,
            "entry": "db.corp.test:5432", "name": "Provider"}
    for values in (said, dict(reversed(said.items()))):
        text = i18n.translate_with("The provider of “{name}” gave no token: {why_said}", "en", **values)
        assert text.startswith("The provider of “Provider” gave no token: This address may not be called: Blocked by the SSRF "
                               "guard: db.corp.test is an address of a private network.") and "{" not in text
    assert "adresa vnitřní sítě" in i18n.translate_with(MESSAGES["blocked"], "cs", **said)
    assert i18n.translate_with("{odd_said}", "en", odd_said="again {odd_said}") == "again {odd_said}"  # never without end
