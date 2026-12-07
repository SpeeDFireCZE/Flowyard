# SPDX-License-Identifier: AGPL-3.0-or-later
"""The app shell (base.html): the skip link, the side panel with the menu and its foot for
signed-in pages, the public layout before sign-in, the icons, and the style sheets of every page."""
import html
import re
from html.parser import HTMLParser

import pytest
from starlette.testclient import TestClient

import flowyard
from flowyard import i18n, outage
from flowyard.db import DatabaseUnavailable
from flowyard.models import User
from flowyard.web import navigation
from flowyard.web.base import templates
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login, sign_in_cookie

STYLESHEETS = ["/static/css/fonts.css", "/static/css/tokens.css", "/static/css/app.css", "/static/css/dialogs.css",
               "/static/css/overview.css", "/static/css/elements.css", "/static/css/glass.css",
               "/static/css/motion.css", "/static/css/still.css"]  # glass: plan 50, motion: plan 54, still: 7. 12.
SIGNED_IN_PAGES = ("/", "/account", "/settings", "/no-such-page")
ICONS = ("overview", "workflow", "plus", "more", "search", "settings", "menu", "sun", "moon", "chevron-right",
         "chevron-left", "close", "check", "alert", "info", "mark")
# The side panel: from its <div> to <main>, which follows it.
SIDEBAR = re.compile(r'<div class="sidebar"[^>]*>.*?(?=<main id="content")', re.DOTALL)
MAIN = re.compile(r'<main id="content"[^>]*>')
FORM = re.compile(r'<form\b[^>]*\baction="([^"]+)"[^>]*>(.*?)</form>', re.DOTALL)
HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)"[^>]*>')


class Focusable(HTMLParser):
    """The elements inside <body> that Tab reaches, in order, as (tag, attributes)."""

    def __init__(self) -> None:
        super().__init__()
        self.in_body = False
        self.found: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "body":
            self.in_body = True
        elif self.in_body and self._reachable(tag, attributes):
            self.found.append((tag, attributes))

    @staticmethod
    def _reachable(tag, attributes) -> bool:
        if attributes.get("tabindex") == "-1" or "disabled" in attributes:
            return False
        if tag == "input":
            return attributes.get("type") != "hidden"
        return (tag == "a" and "href" in attributes) or tag in ("button", "select", "textarea") \
            or "tabindex" in attributes


def focusable(html: str) -> list[tuple[str, dict[str, str | None]]]:
    parser = Focusable()
    parser.feed(html)
    return parser.found


def sidebar(html: str) -> str:
    found = SIDEBAR.findall(html)
    assert len(found) == 1, "one side panel"
    return found[0]


def rename(client, user_id: int, name: str) -> None:
    with client.app.state.database.session() as session:
        session.get(User, user_id).name = name


def stylesheets(html: str) -> list[str]:
    """The style sheets of the page, without the one for browsers without JavaScript."""
    html = re.sub(r"(/static/[^\"?]+)\?v=[0-9a-f]{12}", r"\1", html)  # the files' versions (base.asset, plan 52)
    # motion.css and still.css carry the media of the account's motion (templates/_look.html, 7. 12.)
    return re.findall(r'<link rel="stylesheet" href="([^"]+)"(?: media="[^"]*")?>',
                      re.sub(r"<noscript>.*?</noscript>", "", html, flags=re.DOTALL))


def outage_page() -> str:
    error = DatabaseUnavailable("Cannot use the database: {reason}", {"reason": "test"})
    return TestClient(outage.outage_app(outage.problem_for(error))).get("/").text


# --- skip link and landmarks ----------------------------------------------------------------

def assert_skip_link_first(html: str, path: str) -> None:
    tag, attributes = focusable(html)[0]
    assert tag == "a" and "skip-link" in (attributes.get("class") or "").split(), path
    assert attributes.get("href") == "#content", path
    assert len(re.findall(r'\bid="content"', html)) == 1, path
    # <main> takes the focus when the skip link (or a closed toast) sends it there, in every browser.
    main = MAIN.findall(html)
    assert len(main) == 1 and 'tabindex="-1"' in main[0], path


def test_skip_link_is_the_first_stop_on_every_page(client, owner):
    for path in ("/login", "/no-such-page"):
        assert_skip_link_first(client.get(path).text, path)
    sign_in_cookie(client, owner[0].id)
    for path in SIGNED_IN_PAGES:
        assert_skip_link_first(client.get(path).text, path)
    assert_skip_link_first(outage_page(), "outage")


def test_skip_link_is_translated(client, owner):
    sign_in_cookie(client, owner[0].id)
    client.put("/api/v1/me/language", json={"language": "cs"}, headers={"X-Flowyard": "1"})
    assert i18n.translate("Skip to content", "cs") != "Skip to content"
    assert i18n.translate("Skip to content", "cs") in client.get("/").text


def test_signed_in_page_has_the_side_panel_and_main(client, owner):
    sign_in_cookie(client, owner[0].id)
    page = client.get("/").text
    panel = sidebar(page)
    assert '<main id="content"' in page and 'class="public"' not in page
    # The panel holds the main menu (a <nav> landmark); it is no "complementary" <aside> around it.
    assert "<aside" not in page and panel.count("<nav ") == 1
    assert 'href="/"' in panel and "Flowyard" in panel  # the mark and the name link home
    assert f'aria-label="{i18n.translate("Main menu", "en")}"' in panel


def test_public_pages_have_no_side_panel(client, owner):
    for page in (client.get("/login").text, client.get("/no-such-page").text, outage_page()):
        assert '<div class="sidebar"' not in page and "<aside" not in page
        main = MAIN.findall(page)
        assert len(main) == 1 and 'class="public"' in main[0]
        assert "Flowyard" in page.split(main[0], 1)[1]


# --- the menu --------------------------------------------------------------------------------

def current_links(panel: str) -> list[str]:
    return re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*\baria-current="page"', panel)


@pytest.mark.parametrize(("path", "current"), [("/", ["/"]), ("/settings", ["/settings"]),
                                              ("/account", ["/account"]), ("/no-such-page", [])])
def test_the_current_page_is_marked(client, owner, path, current):
    sign_in_cookie(client, owner[0].id)
    assert current_links(sidebar(client.get(path).text)) == current


def test_the_menu_shows_the_items_of_menu_for(client, owner):
    sign_in_cookie(client, owner[0].id)
    panel = sidebar(client.get("/").text)
    for item in navigation.MENU:
        assert f'href="{item.href}"' in panel and i18n.translate(item.label, "en") in panel


def test_a_member_sees_no_settings_in_the_menu(client, owner):
    with client.app.state.database.session() as session:
        member = User(email="member@example.com", name="Mia Member", instance_role="member")
        session.add(member)
        session.flush()
        member_id = member.id
    sign_in_cookie(client, member_id)
    panel = sidebar(client.get("/").text)
    assert 'href="/settings"' not in panel and 'href="/"' in panel


def test_phone_menu_works_without_script(client, owner):
    """On a phone the panel is a row with a menu button: a checkbox and its label (no JS), the
    label naming the page."""
    sign_in_cookie(client, owner[0].id)
    panel = sidebar(client.get("/settings").text)
    checkbox = re.search(r'<input type="checkbox" id="nav-toggle"[^>]*>', panel)
    # After Back the browser would restore a menu left open: it must not remember the state.
    assert checkbox and 'autocomplete="off"' in checkbox.group(0)
    label = re.search(r'<label for="nav-toggle"[^>]*>(.*?)</label>', panel, re.DOTALL)
    assert label and i18n.translate("Settings", "en") in label.group(1)


@pytest.mark.parametrize("language", ["en", "cs"])
def test_the_menu_button_is_named_by_one_translated_text(client, owner, language):
    """Screen readers hear "Main menu: <page>" as one translated text (its punctuation and
    order are the language's); the page name shown is hidden from them, so it is not read twice."""
    sign_in_cookie(client, owner[0].id)
    client.put("/api/v1/me/language", json={"language": language}, headers={"X-Flowyard": "1"})
    label = re.search(r'<label for="nav-toggle"[^>]*>(.*?)</label>', sidebar(client.get("/settings").text),
                      re.DOTALL).group(1)
    page = i18n.translate("Settings", language)
    spoken = re.findall(r'<span class="sr-only">([^<]*)</span>', label)
    assert spoken == [i18n.translate_with("Main menu: {page}", language, page=page)]
    assert re.search(rf'<span class="menu-button-text" aria-hidden="true">{re.escape(page)}</span>', label)
    assert i18n.translate("Main menu: {page}", "cs") != "Main menu: {page}"


def test_the_menu_button_escapes_a_page_title_once():
    """The page title comes rendered (escaped) from its block: it goes into the text unescaped
    and is escaped once with it, so a screen reader hears "A & B", not "A &amp; B"."""
    from starlette.requests import Request

    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": []})
    rendered = templates.env.from_string('{% extends "base.html" %}{% block title %}{{ "A & B" }}{% endblock %}').render(
        request=request, viewer={"id": 1, "name": "Olivia", "instance_role": "admin"}, csrf_token="t",
        theme="dark")
    label = re.search(r'<label for="nav-toggle"[^>]*>(.*?)</label>', rendered, re.DOTALL).group(1)
    assert re.findall(r'<span class="sr-only">([^<]*)</span>', label) == ["Main menu: A &amp; B"]
    assert '<span class="menu-button-text" aria-hidden="true">A &amp; B</span>' in label


# --- the foot of the panel -------------------------------------------------------------------

def form_fields(panel: str, action: str) -> dict[str, str]:
    bodies = [body for found_action, body in FORM.findall(panel) if found_action == action]
    assert len(bodies) == 1, action
    return {name: html.unescape(value) for name, value in HIDDEN.findall(bodies[0])}


@pytest.mark.parametrize("path", ["/", "/settings", "/account"])
def test_quick_theme_switch_returns_to_the_page(client, owner, path):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    fields = form_fields(sidebar(client.get(path).text), "/account/theme")
    assert fields["next"] == path and fields["theme"] == "light" and fields["csrf_token"]
    response = client.post("/account/theme", data=fields)  # the switch as the browser sends it
    assert (response.status_code, response.headers["location"]) == (303, path)
    panel = sidebar(client.get(path).text)
    assert form_fields(panel, "/account/theme")["theme"] == "dark"
    assert i18n.translate("Switch to dark theme", "en") in panel


@pytest.mark.parametrize(("path", "back"), [
    ("/settings?section=interface", "/settings?section=interface"),
    ("/settings?section=interface&saved=interface", "/settings?section=interface"),
    ("/settings?saved=interface&section=interface", "/settings?section=interface"),
    ("/account?saved=theme", "/account"),
    ("/?saved=language", "/"),
])
def test_quick_theme_switch_keeps_the_query_but_not_the_toast(client, owner, path, back):
    """The switch comes back to the page as it was asked for, its query included, but without
    ?saved=, so the toast of the last save does not come again."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    fields = form_fields(sidebar(client.get(path).text), "/account/theme")
    assert fields["next"] == back
    response = client.post("/account/theme", data=fields)
    assert (response.status_code, response.headers["location"]) == (303, back)
    assert client.get(back).status_code == 200


def _refused_password(client):
    return client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                  "current_password": "wrong", "new_password": "brand-new-password"})


def _refused_default_language(client):
    return client.post("/settings/interface", data={"csrf_token": form_token(client, "/settings"),
                                                    "default_language": "xx"})


def _refused_language(client):
    return client.post("/account/language", data={"csrf_token": form_token(client, "/account"), "language": "xx"})


@pytest.mark.parametrize(("refuse", "back"), [(_refused_password, "/account"), (_refused_language, "/account"),
                                              (_refused_default_language, "/settings?section=interface")])
def test_quick_theme_switch_on_a_refused_form_goes_to_the_page_of_the_form(client, owner, refuse, back):
    """A page that a refused POST drew cannot be asked for again (the address only takes POST):
    the switch goes to the address of its page instead, and that page answers."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    refused = refuse(client)
    assert refused.status_code == 422
    fields = form_fields(sidebar(refused.text), "/account/theme")
    assert fields["next"] == back
    response = client.post("/account/theme", data=fields)
    assert (response.status_code, response.headers["location"]) == (303, back)
    assert client.get(back).status_code == 200
    with client.app.state.database.session() as session:
        assert session.get(User, owner[0].id).theme == "light"


def test_quick_theme_switch_on_another_refused_post_goes_home(client, owner):
    """A POST page without a page of its own (here the 403 of a forged form) sends the switch
    to the start page."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    refused = client.post("/account/password", data={"csrf_token": "forged", "current_password": "x",
                                                     "new_password": "brand-new-password"})
    assert refused.status_code == 403
    assert form_fields(sidebar(refused.text), "/account/theme")["next"] == "/"


def test_quick_theme_switch_names_the_other_theme(client, owner):
    sign_in_cookie(client, owner[0].id)
    panel = sidebar(client.get("/").text)
    assert i18n.translate("Switch to light theme", "en") in panel
    assert i18n.translate("Switch to dark theme", "en") not in panel
    client.put("/api/v1/me/language", json={"language": "cs"}, headers={"X-Flowyard": "1"})
    panel = sidebar(client.get("/").text)
    assert i18n.translate("Switch to light theme", "cs") == "Přepnout na světlý vzhled"
    assert i18n.translate("Switch to light theme", "cs") in panel
    assert i18n.translate("Switch to dark theme", "cs") == "Přepnout na tmavý vzhled"


def test_sign_out_is_in_the_foot(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    fields = form_fields(sidebar(client.get("/").text), "/logout")
    assert client.post("/logout", data=fields).headers["location"] == "/login"


def test_foot_shows_the_version_and_the_licence(client, owner):
    sign_in_cookie(client, owner[0].id)
    panel = sidebar(client.get("/").text)
    assert flowyard.__version__ in panel and "AGPL-3.0-or-later" in panel


def account_button(panel: str) -> str:
    found = re.findall(r'<a\b[^>]*\bclass="account-button"[^>]*>.*?</a>', panel, re.DOTALL)
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize(("name", "initials"), [("Olivia Owner", "OO"), ("Ž", "Ž"), ("", "?"),
                                                 ("ana maría lópez", "AM")])
def test_account_button_shows_the_initials(client, owner, name, initials):
    rename(client, owner[0].id, name)
    sign_in_cookie(client, owner[0].id)
    button = account_button(sidebar(client.get("/").text))
    assert 'href="/account"' in button
    assert re.search(rf'<span class="avatar"[^>]*>{re.escape(initials)}</span>', button)


def test_account_button_shows_the_name_and_the_translated_role(client, owner):
    rename(client, owner[0].id, "Olivia Owner")
    sign_in_cookie(client, owner[0].id)
    button = account_button(sidebar(client.get("/").text))
    assert "Olivia Owner" in button and i18n.translate("Admin", "en") in button
    client.put("/api/v1/me/language", json={"language": "cs"}, headers={"X-Flowyard": "1"})
    button = account_button(sidebar(client.get("/").text))
    assert i18n.translate("Admin", "cs") != "Admin" and i18n.translate("Admin", "cs") in button


def test_initials_filter():
    assert [navigation.initials(name) for name in ("Olivia Owner", "Ž", "", None, "  a  b  c ", "olivia")] \
        == ["OO", "Ž", "?", "?", "AB", "O"]


# --- icons -----------------------------------------------------------------------------------

def render_icon(name: str, size: int | None = None) -> str:
    call = f'icon("{name}")' if size is None else f'icon("{name}", {size})'
    return templates.env.from_string('{% from "_icons.html" import icon %}' + "{{ " + call + " }}").render()


@pytest.mark.parametrize("name", ICONS)
def test_icons_are_outline_strokes_in_the_current_colour(name):
    svg = render_icon(name)
    assert svg.startswith("<svg") and 'viewBox="0 0 24 24"' in svg and 'aria-hidden="true"' in svg
    assert 'width="20"' in svg and 'height="20"' in svg and 'fill="none"' in svg
    assert 'stroke="currentColor"' in svg and 'stroke-linecap="round"' in svg
    assert 'stroke-width="2"' in svg if name == "mark" else 'stroke-width="1.8"' in svg
    assert re.search(r'<path d="M[^"]+"', svg), name


def test_icon_size_and_the_mark():
    assert 'width="22"' in render_icon("mark", 22) and 'height="22"' in render_icon("mark", 22)
    assert '<path d="M3 8h18M3 16h18M7 8l10 8"' in render_icon("mark")


# --- style sheets ----------------------------------------------------------------------------

def test_every_page_links_the_new_style_sheets(client):
    pages = {"/setup": client.get("/setup").text}
    from flowyard import accounts

    with client.app.state.database.session() as session:
        owner = accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD,
                                            language=None)
    pages.update({"/login": client.get("/login").text, "anonymous 404": client.get("/no-such-page").text,
                  "outage": outage_page()})
    sign_in_cookie(client, owner.id)
    pages.update({path: client.get(path).text for path in SIGNED_IN_PAGES})
    for name, page in pages.items():
        sheets = stylesheets(page)
        if name in SIGNED_IN_PAGES:  # and the colours of the projects one sees (web/project_colors.py)
            assert sheets[:-1] == STYLESHEETS and sheets[-1].startswith("/project-colors.css?v="), name
        else:
            assert sheets == STYLESHEETS, name
        assert "style.css" not in page, name
    for sheet in STYLESHEETS:
        assert client.get(sheet).status_code == 200
    assert client.get("/static/style.css").status_code == 404  # the old style sheet is gone
