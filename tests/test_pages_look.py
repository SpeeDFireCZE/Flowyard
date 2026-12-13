# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every page of this stage in the calm look (spec §9): the overview as the start page, My account with its
cards, the settings with their tabs, the error pages in the shell or on their own; and none of
them with an inline style or script, in English or in Czech."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import select

from flowyard import accounts, i18n, instance_settings
from flowyard.models import AuditEvent, User
from flowyard.web import base
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login, sign_in_cookie
from tests.test_forms import Page
from tests.test_no_inline_js import inline_problems

API = {"X-Flowyard": "1"}
# The headings of My account for an owner: the cards, then the dialog New key of the card API keys.
# panel: plan 51; motion and background: the owner, 7. 12. (tests/test_look_choices.py)
ACCOUNT_CARDS = ["Profile", "Language", "Theme", "Side panel", "Motion", "Background", "Password", "Sign-ins",
                 "API keys", "New key"]
SOURCES = {"local": "Local account", "ldap": "Directory (LDAP)", "oidc": "Single sign-on (OIDC)"}


def add_user(client, *, role="member", auth_source="local", theme=None, name="Mia Member") -> int:
    with client.app.state.database.session() as session:
        user = User(email=f"{role}-{auth_source}@example.com", name=name, instance_role=role,
                    auth_source=auth_source, theme=theme,
                    password_hash=accounts.hash_password("member-password-1") if auth_source == "local" else None)
        session.add(user)
        session.flush()
        return user.id


def page_of(client, path: str) -> Page:
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    return Page(response.text)


def texts(elements) -> list[str]:
    return [" ".join(element.text.split()) for element in elements]


def radios(page: Page, name: str) -> list[tuple[str, bool]]:
    return [(r.attrs.get("value"), "checked" in r.attrs) for r in page.find("input", type="radio", name=name)]


def use_language(client, language: str) -> None:
    assert client.put("/api/v1/me/language", json={"language": language}, headers=API).status_code == 200


def forms_to(html: str, action: str) -> list[str]:
    return re.findall(rf'<form\b[^>]*\baction="{re.escape(action)}"[^>]*>(.*?)</form>', html, re.DOTALL)


# --- My account -----------------------------------------------------------------------------------

@pytest.mark.parametrize("language", ["en", "cs"])
def test_my_account_has_the_profile_language_theme_and_password_cards(client, owner, language):
    sign_in_cookie(client, owner[0].id)
    use_language(client, language)
    page = page_of(client, "/account")
    assert texts(page.find("h2")) == [i18n.translate(title, language) for title in ACCOUNT_CARDS]


@pytest.mark.parametrize("source", ["ldap", "oidc"])
def test_a_directory_account_has_no_password_card(client, owner, source):
    sign_in_cookie(client, add_user(client, auth_source=source))
    response = client.get("/account")
    page = Page(response.text)
    # The card API keys only says that such an account can't have keys yet (tests/test_my_account_keys.py).
    assert texts(page.find("h2")) == ["Profile", "Language", "Theme", "Side panel", "Motion", "Background", "Sign-ins",
                                      "API keys"]  # Sign-ins for every kind of account (13. 12.)
    assert not page.find("form", action="/account/password") and not page.find("input", type="password")


def test_my_account_head_shows_the_initials_the_name_and_the_translated_role(client, owner):
    sign_in_cookie(client, add_user(client, role="admin", name="Ana María López"))
    for language in ("en", "cs"):
        use_language(client, language)
        page = page_of(client, "/account")
        head = page.find(cls="page-head")
        assert len(head) == 1
        assert texts(page.find("h1")) == [i18n.translate("My account", language)]
        assert texts(page.find(cls="avatar-large")) == ["AM"]
        text = texts(head)[0]
        assert "Ana María López" in text and i18n.translate("Admin", language) in text, language
    assert i18n.translate("Admin", "cs") != "Admin"


@pytest.mark.parametrize("source", ["local", "ldap", "oidc"])
def test_the_profile_shows_name_email_and_where_the_account_comes_from_read_only(client, owner, source):
    sign_in_cookie(client, add_user(client, auth_source=source, name="Mia Member"))
    for language in ("en", "cs"):
        use_language(client, language)
        page = page_of(client, "/account")
        facts = texts(page.find("dl", cls="facts"))
        assert len(facts) == 1
        for value in ("Mia Member", f"member-{source}@example.com", i18n.translate(SOURCES[source], language)):
            assert value in facts[0], (value, language)
        for name in ("name", "email"):  # shown, not editable
            assert not page.find("input", name=name), name
    assert i18n.translate(SOURCES["ldap"], "cs") != SOURCES["ldap"]


def test_the_language_card_offers_the_instance_language_first_and_marks_the_choice(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = page_of(client, "/account")
    assert radios(page, "language") == [("", True), ("cs", False), ("en", False)]
    assert page.find(role="radiogroup", id="field-language")
    assert "Same as the instance" in texts(page.find("label", cls="radio-card"))[0]
    use_language(client, "cs")
    assert radios(page_of(client, "/account"), "language") == [("", False), ("cs", True), ("en", False)]


@pytest.mark.parametrize(("stored", "checked"), [(None, "dark"), ("dark", "dark"), ("light", "light")])
def test_the_theme_card_checks_the_users_theme(client, owner, stored, checked):
    sign_in_cookie(client, add_user(client, theme=stored))
    page = page_of(client, "/account")
    assert radios(page, "theme") == [("dark", checked == "dark"), ("light", checked == "light")]
    assert page.find(role="radiogroup", id="field-theme")
    descriptions = texts([one for one in page.find(cls="radio-card-description") if one.inside(id="field-theme")])
    assert len(descriptions) == 2 and all(descriptions)  # one sentence for each theme


def test_the_theme_card_saves_through_its_own_form_back_to_my_account(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    html = client.get("/account").text
    card = [form for form in forms_to(html, "/account/theme") if 'type="radio"' in form]
    assert len(card) == 1
    assert 'name="next"' not in card[0]  # the quick switch in the panel sends next; the card does not
    assert i18n.translate("Save theme", "en") in card[0]
    response = client.post("/account/theme", data={"csrf_token": form_token(client, "/account"), "theme": "light"})
    assert (response.status_code, response.headers["location"]) == (303, "/account?saved=theme")
    assert radios(page_of(client, "/account"), "theme") == [("dark", False), ("light", True)]


def test_the_password_card_says_how_long_the_password_must_be(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = page_of(client, "/account")
    hint = page.by_id("field-new_password-hint")
    assert hint is not None
    assert str(accounts.MIN_PASSWORD_LENGTH) in hint.text


# --- the overview, the start page ----------------------------------------------------------------

def test_czech_names_my_account_as_a_section():
    """A page name after a preposition stays undeclined in Czech: the texts name My account as a
    section ("in the section My account"), never with the bare preposition."""
    czech = json.loads((Path(i18n.__file__).resolve().parent / "translations" / "cs.json").read_text(encoding="utf-8"))
    assert [text for text in czech.values() if "v Můj účet" in text] == []


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
def test_the_overview_links_only_to_pages_that_exist(client, owner, role):
    """The welcome of the look plan is gone: the start page is the overview (tests/test_overview_pages.py)."""
    sign_in_cookie(client, owner[0].id if role == "owner" else add_user(client, role=role))
    page = page_of(client, "/")
    assert texts(page.find("h1")) == [i18n.translate("Overview", "en")]
    assert not page.find(cls="welcome") and i18n.translate("Overview", "cs") == "Přehled"
    hrefs = sorted({e.attrs["href"].split("#")[0] or "/" for e in page.elements
                    if (e.attrs.get("href") or "").startswith("/")})
    assert "/account" in hrefs
    for href in hrefs:
        assert client.get(href).status_code != 404, href


# --- settings -------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/settings", "/settings?section=interface", "/settings?section=nonsense",
                                  "/settings?section="])
def test_settings_mark_the_interface_tab_as_current(client, owner, path):
    sign_in_cookie(client, owner[0].id)
    page = page_of(client, path)
    tab = page.find("a", href="/settings?section=interface")
    assert len(tab) == 1
    assert tab[0].attrs.get("aria-current") == "page" and texts(tab) == ["Interface"]
    # the options of the tabs (the page's list of time zones has options too)
    tabs = ("interface", "users", "groups", "sign-in", "api", "runs", "log", "updates", "trash")
    assert [(o.attrs.get("value"), "selected" in o.attrs) for o in page.find("option") if o.attrs.get("value") in tabs] == \
        [("interface", True), ("users", False), ("groups", False), ("sign-in", False), ("api", False), ("runs", False),
         ("log", False), ("updates", False), ("trash", False)]
    assert page.find("a", href="/settings")[0].attrs.get("aria-current") == "page"  # the menu
    assert page.find(role="radiogroup", id="field-default_language")


@pytest.mark.parametrize("language", ["en", "cs"])
def test_without_a_stored_language_settings_check_english(client, owner, language):
    """Only languages to choose from, no "follow the browser": nothing stored is English."""
    sign_in_cookie(client, owner[0].id)
    use_language(client, language)
    page = page_of(client, "/settings")
    assert radios(page, "default_language") == [("cs", False), ("en", True)]
    assert texts([one for one in page.find("label", cls="radio-card")
                  if one.inside(id="field-default_language")]) == ["Čeština", "English"]


def test_a_stored_language_is_checked_in_settings(client, owner):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    sign_in_cookie(client, owner[0].id)
    assert radios(page_of(client, "/settings"), "default_language") == [("cs", True), ("en", False)]


def _stored(client) -> str | None:
    with client.app.state.database.session() as session:
        return instance_settings.stored_default_language(session)


@pytest.mark.parametrize("stored", [None, "cs"])
def test_saving_no_default_language_is_refused(client, owner, stored):
    """The card has no empty choice any more; an empty one (a tampered form) changes nothing."""
    if stored:
        with client.app.state.database.session() as session:
            instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, stored)
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/settings/interface", data={"csrf_token": form_token(client, "/settings"),
                                                        "default_language": ""})
    assert response.status_code == 422
    assert _stored(client) == stored
    with client.app.state.database.session() as session:
        assert session.scalar(select(AuditEvent).where(AuditEvent.action == "settings.default_language_changed")) is None


# --- error pages ----------------------------------------------------------------------------------

def test_a_404_of_a_signed_in_user_is_a_card_in_the_shell(client, owner):
    sign_in_cookie(client, owner[0].id)
    response = client.get("/no-such-page")
    assert response.status_code == 404
    page = Page(response.text)
    assert page.find("div", cls="sidebar") and page.find("main", cls="main")
    assert page.find("section", cls="error-card")
    assert texts(page.find("h1")) == ["Page not found"]
    assert texts(page.find("p", cls="error-text")) == [i18n.translate(base.error_sentence(404), "en")]
    back = page.find("a", cls="btn", href="/")
    assert texts(back) == ["Back to the start page"]


def test_a_404_before_sign_in_is_a_card_without_the_shell(client, owner):
    with client.app.state.database.session() as session:
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, "cs")
    page = Page(client.get("/no-such-page").text)
    assert not page.find("div", cls="sidebar") and page.find("main", cls="public") and page.find("section", cls="error-card")
    assert texts(page.find("p", cls="error-text")) == [i18n.translate(base.error_sentence(404), "cs")]
    assert page.find("a", href="/")


def test_every_error_has_one_sentence_in_both_languages():
    for code in (400, 401, 403, 404, 405, 413, 422, 429, 500, 503):
        sentence = base.error_sentence(code)
        assert sentence and sentence.endswith("."), code
        assert i18n.translate(sentence, "cs") != sentence, code
    assert base.error_sentence(404) != base.error_sentence(403) != base.error_sentence(500)


def test_a_403_page_says_the_account_may_not_open_it(client, owner):
    sign_in_cookie(client, add_user(client, role="member"))
    page = Page(client.get("/settings").text)
    assert texts(page.find("p", cls="error-text")) == [i18n.translate(base.error_sentence(403), "en")]
    assert page.find("div", cls="sidebar")


# --- no inline code, in either language -----------------------------------------------------------

@pytest.mark.parametrize("language", ["en", "cs"])
def test_no_page_has_inline_code(client, language):
    with client.app.state.database.session() as session:  # the pages before sign-in in this language
        instance_settings.set(session, instance_settings.DEFAULT_LANGUAGE_KEY, language)
    pages = {"/setup": client.get("/setup")}
    pages["setup with problems"] = client.post("/setup", data={
        "csrf_token": form_token(client, "/setup"), "email": "x", "name": "", "password": "short"})
    with client.app.state.database.session() as session:
        owner = accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia Owner",
                                            password=OWNER_PASSWORD, language=None)
    pages["/login"] = client.get("/login")
    pages["anonymous 404"] = client.get("/no-such-page")
    sign_in_cookie(client, owner.id)
    use_language(client, language)
    for path in ("/", "/account", "/account?saved=theme", "/settings", "/settings?section=interface",
                 "/settings?saved=interface", "/no-such-page"):
        pages[path] = client.get(path)
    pages["password problems"] = client.post("/account/password", data={
        "csrf_token": form_token(client, "/account"), "current_password": "wrong", "new_password": "short"})
    for name, response in pages.items():
        assert f'<html lang="{language}"' in response.text, name
        assert inline_problems(response.text) == [], name


def test_a_toast_fades_by_itself_when_app_js_did_not_run():
    """Left from the look review: with JavaScript on but app.js not loaded, a success toast floated
    over the page for good. app.js marks <html data-js>; without the mark app.css fades the toast."""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "flowyard" / "static"
    css = (static / "css" / "app.css").read_text(encoding="utf-8")
    assert "html:not([data-js]) .toast-success" in css and "@keyframes toast-away" in css
    script = (static / "js" / "app.js").read_text(encoding="utf-8")
    assert 'document.documentElement.setAttribute("data-js", "")' in script
    # As specific as app.css's fade, or noscript.css loses (review of plan 11, I1; the walk-through
    # checks the computed animation without JavaScript).
    assert "html:not([data-js]) .toast-success, html:not([data-js]) .toast-info { animation: none; }" in \
        (static / "css" / "noscript.css").read_text(encoding="utf-8")


@pytest.mark.parametrize("section, cards", [("interface", 2), ("email", 2), ("updates", 3), ("api", 2), ("log", 2),
                                            ("sign-in", 3), ("tasks", 2), ("notifications", 4)])
def test_a_settings_page_puts_its_cards_side_by_side(client, owner, section, cards):
    """The review of the GUI, 4. 12.: the form cards of a settings page in a grid (two columns where the page is
    wide), tables of the whole width outside it."""
    sign_in_cookie(client, owner[0].id)
    page = client.get(f"/settings?section={section}").text
    grids = re.findall(r'<div class="settings-grid">(.*?</section>)\n</div>', page, flags=re.S)
    assert grids and sum(grid.count('<section class="card') for grid in grids) >= cards
    assert all("<table" not in grid for grid in grids)


def test_a_file_field_has_its_button_in_the_middle_of_the_box():
    """The owner, 7. 12.: in every dialog that takes a file (Import a workflow, a custom step, a backup, a credential),
    Choose a file sat at the top of the box: a file field is as high as the others, its button centred in it."""
    import re

    css = (Path(__file__).resolve().parents[1] / "flowyard" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    field = re.search(r'input\[type="file"\] \{([^}]*)\}', css)
    button = re.search(r'input\[type="file"\]::file-selector-button \{([^}]*)\}', css)
    assert field and "height: auto" in field.group(1) and "padding" in field.group(1)
    assert button and "vertical-align: middle" in button.group(1)


def test_the_file_button_answers_the_pointer():
    """The owner, 7. 12.: Choose a file felt dead: a hover tints it as any button, a press squeezes it briefly (only
    for who does not ask for less motion: motion.css, linked with the media of the account's choice, _look.html)."""
    static = Path(__file__).resolve().parents[1] / "flowyard" / "static" / "css"
    css = (static / "app.css").read_text(encoding="utf-8")
    motion = (static / "motion.css").read_text(encoding="utf-8")
    assert 'input[type="file"]:hover::file-selector-button' in css
    assert re.search(r'input\[type="file"\]:active::file-selector-button \{[^}]*scale\(', motion)
