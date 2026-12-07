# SPDX-License-Identifier: AGPL-3.0-or-later
"""A translation is text from outside (Weblate, a pull request): a hostile one must not put
markup into a page. Every Czech text becomes a script tag and the pages must show it escaped;
the templates and the code must not switch escaping off."""
import json
import re
from pathlib import Path

import pytest
from markupsafe import Markup

import flowyard
from flowyard import accounts, i18n, instance_settings
from flowyard.web import base
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, sign_in_cookie

pytestmark = pytest.mark.guard

ATTACK = '</p><script>alert("fy")</script>'
RAW = '<script>alert("fy")'
ESCAPED = "&lt;script&gt;alert"

PACKAGE_DIR = Path(flowyard.__file__).resolve().parent
TEMPLATE_PATTERNS = {"|safe": re.compile(r"\|\s*safe\b"),
                     "autoescape false": re.compile(r"\bautoescape\s+false\b", re.IGNORECASE)}
PYTHON_PATTERNS = {"Markup(": re.compile(r"\bMarkup\s*\("),
                   "autoescape=False": re.compile(r"\bautoescape\s*=\s*False\b")}
# Exceptions as (path relative to flowyard/, pattern name). Each one needs a comment saying
# why the text it lets through can never come from a user or a translation.
ALLOWED: set[tuple[str, str]] = {
    # The release notes of a new version (GitHub's text): release_notes.to_html escapes the whole
    # text first and only then adds its own tags, links only http(s) (tests/test_release_notes.py).
    # No translation goes into them.
    ("web/navigation.py", "Markup("),
    # The {{ }} expressions of steps (design of runs, B2): they make data for the next step, never
    # HTML; a page shows a run's data through its own escaped templates.
    ("engine/expressions.py", "autoescape=False"),
}


def attack_translation() -> dict[str, str]:
    """Every key of en.json, and every Czech plural form of a plural key, translated as ATTACK."""
    english = json.loads((i18n.TRANSLATIONS_DIR / "en.json").read_text(encoding="utf-8"))
    table = {}
    for key in english:
        table[key] = ATTACK
        stem, _, form = key.rpartition("_")
        if stem and form in i18n.PLURAL_TAGS["en"]:
            table.update({f"{stem}_{tag}": ATTACK for tag in i18n.PLURAL_TAGS["cs"]})
    return table


def assert_escaped(response, path):
    assert response.status_code in (200, 404), path
    assert RAW not in response.text, f"{path} shows a translation as markup"
    assert ESCAPED in response.text, f"{path} did not show the hostile translation at all"


def test_hostile_translation_is_escaped_on_every_page(client, monkeypatch):
    monkeypatch.setitem(i18n.TRANSLATIONS, "cs", attack_translation())
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    assert_escaped(client.get("/setup"), "/setup")
    with client.app.state.database.session() as session:
        owner = accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD,
                                            language="cs")
    assert_escaped(client.get("/login"), "/login")
    sign_in_cookie(client, owner.id)
    for path in ("/", "/projects", "/account", "/settings", "/settings?section=log", "/settings?section=updates",
                 "/no-such-page"):
        assert_escaped(client.get(path), path)


def test_hostile_translation_stays_out_of_the_waiting_page_script(client, monkeypatch):
    """The page shown while Flowyard restarts puts translated words into its script (as JSON)."""
    from flowyard import restart, updates

    monkeypatch.setitem(i18n.TRANSLATIONS, "cs", attack_translation())
    monkeypatch.setattr(restart, "schedule", lambda app, delay=1.0: None)
    monkeypatch.setattr(updates, "update", lambda db, settings, **kw: updates.UpdateResult(True, updates.UPDATED))
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
        owner = accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD,
                                            language="cs")
    sign_in_cookie(client, owner.id)
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/settings?section=updates").text)[1]
    for path in ("/settings/update", "/settings/restart"):
        response = client.post(path, data={"csrf_token": token})
        assert response.status_code == 200, path
        assert RAW not in response.text and ESCAPED in response.text, path
        assert response.text.count("</script>") == 1, path


def test_hostile_translation_is_escaped_on_the_outage_page(monkeypatch):
    """The page run.py shows when Flowyard cannot start is a Starlette app of its own."""
    from starlette.testclient import TestClient

    from flowyard import outage
    from flowyard.db import DatabaseUnavailable

    monkeypatch.setitem(i18n.TRANSLATIONS, "cs", attack_translation())
    for error in (DatabaseUnavailable("Cannot use the database {database}: {reason}",
                                      {"database": "sqlite:///x.db", "reason": "disk I/O error"}, retryable=True),
                  instance_settings.EncryptionKeyChanged("The encryption key is wrong.")):
        response = TestClient(outage.outage_app(outage.problem_for(error))).get("/", headers={"Accept-Language": "cs"})
        assert response.status_code == 503
        assert RAW not in response.text and ESCAPED in response.text, type(error).__name__


def test_attack_text_does_harm_when_not_escaped():
    template = base.templates.env.from_string("<p>{{ x }}</p>")
    assert RAW in template.render(x=Markup(ATTACK))
    assert ESCAPED in template.render(x=ATTACK)


def unescaped_output(text: str, patterns: dict[str, re.Pattern]) -> list[str]:
    return [name for name, pattern in patterns.items() if pattern.search(text)]


def test_no_unescaped_output():
    templates = sorted((PACKAGE_DIR / "templates").rglob("*.html"))
    sources = sorted(PACKAGE_DIR.rglob("*.py"))
    assert templates and sources
    findings = []
    for files, patterns in ((templates, TEMPLATE_PATTERNS), (sources, PYTHON_PATTERNS)):
        for path in files:
            relative = path.relative_to(PACKAGE_DIR).as_posix()
            findings += [(relative, name) for name in unescaped_output(path.read_text(encoding="utf-8"), patterns)
                         if (relative, name) not in ALLOWED]
    assert findings == [], "keep Jinja's escaping on: no |safe, no autoescape false, no Markup()"


def test_unescaped_check_catches_what_it_should():
    for bad in ("{{ text|safe }}", "{{ text | safe }}", "{% autoescape false %}", "{% AUTOESCAPE False %}"):
        assert unescaped_output(bad, TEMPLATE_PATTERNS), bad
    for bad in ("Markup(text)", "markupsafe.Markup (text)", "Environment(autoescape=False)"):
        assert unescaped_output(bad, PYTHON_PATTERNS), bad
    for good in ("{{ text }}", "{{ text|e }}", "{{ unsafe_name }}", "{% autoescape true %}"):
        assert not unescaped_output(good, TEMPLATE_PATTERNS), good
    for good in ("Markup", "token_urlsafe(32)", "Environment(autoescape=True)"):
        assert not unescaped_output(good, PYTHON_PATTERNS), good
