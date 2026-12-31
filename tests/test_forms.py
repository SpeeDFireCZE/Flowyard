# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forms: each problem is shown at its field (aria-invalid, aria-describedby) and in a summary at
the top that links to the field; typed values come back after a problem; the result of a save is a
toast picked by ?saved= (only known codes); the form macros of _macros.html and the hooks app.js
binds to."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from starlette.requests import Request

import flowyard
from flowyard import accounts, i18n, web_sessions
from flowyard.models import User
from flowyard.web import base, forms
from tests._world import another_sign_in
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login

API = {"X-Flowyard": "1"}
PASSWORD = "correct-horse-battery"
SHORT_PASSWORD = "Password must have at least {min} characters."
WRONG_CURRENT = "The current password is not right."
APP_JS = Path(flowyard.__file__).resolve().parent / "static" / "js" / "app.js"
APP_CSS = Path(flowyard.__file__).resolve().parent / "static" / "css" / "app.css"
NOSCRIPT_CSS = Path(flowyard.__file__).resolve().parent / "static" / "css" / "noscript.css"
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
FIELD_TAGS = ("input", "select", "textarea")


@dataclass(eq=False)
class Element:
    tag: str
    attrs: dict[str, str | None]
    text: str = field(default="")
    # The elements this one stands in, the outermost first.
    parents: list["Element"] = field(default_factory=list, repr=False)

    def classes(self) -> list[str]:
        return (self.attrs.get("class") or "").split()

    def inside(self, tag: str | None = None, **wanted: str) -> Element | None:
        """The nearest element around this one with `tag` and the `wanted` attributes (an
        underscore in a name is a dash), or None."""
        for parent in reversed(self.parents):
            if (tag is None or parent.tag == tag) and all(parent.attrs.get(name.replace("_", "-")) == value
                                                          for name, value in wanted.items()):
                return parent
        return None


class Page(HTMLParser):
    """Every element of a page in order, each with its attributes, the text inside it and the
    elements around it. What stands in a <template> is left out, as a browser leaves it out of the
    page (template_html() reads it)."""

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[Element] = []
        self._open: list[Element] = []
        self._in_template = 0
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self._in_template += 1
        if self._in_template:
            return
        element = Element(tag, dict(attrs), parents=list(self._open))
        self.elements.append(element)
        if tag not in VOID:
            self._open.append(element)

    def handle_endtag(self, tag):
        if tag == "template":
            self._in_template = max(0, self._in_template - 1)
            return
        if self._in_template:
            return
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index].tag == tag:
                del self._open[index:]
                return

    def handle_data(self, data):
        if self._in_template:
            return
        for element in self._open:
            element.text += data

    def find(self, tag: str | None = None, cls: str | None = None, **wanted: str) -> list[Element]:
        return [e for e in self.elements if (tag is None or e.tag == tag) and (cls is None or cls in e.classes())
                and all(e.attrs.get(name.replace("_", "-")) == value for name, value in wanted.items())]

    def by_id(self, element_id: str) -> Element | None:
        found = [e for e in self.elements if e.attrs.get("id") == element_id]
        assert len(found) <= 1, f"id {element_id} is used {len(found)} times"
        return found[0] if found else None

    def field_named(self, name: str) -> Element:
        found = [e for e in self.elements if e.tag in FIELD_TAGS and e.attrs.get("name") == name]
        assert len(found) == 1, f"{len(found)} fields named {name}"
        return found[0]

    def described_by(self, element: Element) -> str:
        """The text of the elements aria-describedby points to (each of them must exist)."""
        texts = []
        for element_id in (element.attrs.get("aria-describedby") or "").split():
            target = self.by_id(element_id)
            assert target is not None, f"aria-describedby points to a missing id {element_id}"
            texts.append(target.text)
        return " ".join(" ".join(texts).split())

    def radio_group(self, name: str) -> Element:
        """The radiogroup of the radio cards named `name` (its id is field-<name>)."""
        found = self.find(role="radiogroup", id=f"field-{name}")
        assert len(found) == 1, f"{len(found)} radio groups field-{name}"
        return found[0]

    def toasts(self) -> list[Element]:
        return self.find(cls="toast")

    def assert_in_page_links_land(self) -> None:
        for link in self.find("a"):
            href = link.attrs.get("href") or ""
            if href.startswith("#"):
                assert self.by_id(href[1:]) is not None, f"the link {href} has no target"


def render(source: str, **values) -> str:
    return base.templates.env.from_string(source).render(**values)


def setup_post(client, **values):
    data = {"csrf_token": form_token(client, "/setup"), "email": "olivia@example.com", "name": "Olivia Owner",
            "password": PASSWORD, **values}
    return client.post("/setup", data=data)


# --- problems at the field and in the summary ---------------------------------------------------

def test_a_short_password_at_setup_is_shown_at_the_field_and_in_the_summary(client):
    response = setup_post(client, password="short")
    assert response.status_code == 422
    page = Page(response.text)
    message = i18n.translate_with(SHORT_PASSWORD, "en", min=accounts.MIN_PASSWORD_LENGTH)
    password = page.field_named("password")
    assert password.attrs.get("id") == "field-password"
    assert password.attrs.get("aria-invalid") == "true"
    assert message in page.described_by(password)
    for name in ("name", "email", "language"):
        assert "aria-invalid" not in page.field_named(name).attrs, name
    links = page.find("a", href="#field-password")
    assert len(links) == 1 and message in " ".join(links[0].text.split())
    assert page.find(cls="problems", role="alert")
    page.assert_in_page_links_land()


def test_every_problem_of_setup_has_its_field(client):
    response = setup_post(client, email="no-address", name=" ", password="short")
    page = Page(response.text)
    for name in ("email", "name", "password"):
        assert page.field_named(name).attrs.get("aria-invalid") == "true", name
        assert page.find("a", href=f"#field-{name}"), name
    page.assert_in_page_links_land()


def test_a_wrong_current_password_is_shown_at_its_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                      "current_password": "wrong",
                                                      "new_password": "brand-new-password"})
    assert response.status_code == 422
    page = Page(response.text)
    current = page.field_named("current_password")
    assert current.attrs.get("aria-invalid") == "true"
    assert i18n.translate(WRONG_CURRENT, "en") in page.described_by(current)
    assert "aria-invalid" not in page.field_named("new_password").attrs
    assert page.find("a", href="#field-current_password")
    page.assert_in_page_links_land()


def test_a_short_new_password_is_shown_at_its_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/password", data={"csrf_token": form_token(client, "/account"),
                                                      "current_password": OWNER_PASSWORD, "new_password": "short"})
    page = Page(response.text)
    new = page.field_named("new_password")
    assert new.attrs.get("aria-invalid") == "true"
    assert i18n.translate_with(SHORT_PASSWORD, "en", min=accounts.MIN_PASSWORD_LENGTH) in page.described_by(new)
    assert "aria-invalid" not in page.field_named("current_password").attrs


def test_an_unknown_language_on_my_account_is_shown_at_the_language_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/language", data={"csrf_token": form_token(client, "/account"),
                                                      "language": "xx"})
    assert response.status_code == 422
    page = Page(response.text)
    language = page.radio_group("language")
    assert language.attrs.get("aria-invalid") == "true"
    assert i18n.translate("Unknown language.", "en") in page.described_by(language)
    page.assert_in_page_links_land()


def test_an_unknown_theme_belongs_to_the_theme_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/account/theme", data={"csrf_token": form_token(client, "/account"), "theme": "blue"})
    assert response.status_code == 422
    page = Page(response.text)
    links = page.find("a", href="#field-theme")
    assert len(links) == 1 and i18n.translate("Unknown theme.", "en") in links[0].text
    theme = page.radio_group("theme")  # the theme card of My account
    assert theme.attrs.get("aria-invalid") == "true"
    assert i18n.translate("Unknown theme.", "en") in page.described_by(theme)
    page.assert_in_page_links_land()


def test_an_unknown_default_language_is_shown_at_its_field(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/settings/interface", data={"csrf_token": form_token(client, "/settings"),
                                                        "default_language": "xx"})
    assert response.status_code == 422
    page = Page(response.text)
    group = page.radio_group("default_language")
    assert group.attrs.get("aria-invalid") == "true"
    assert i18n.translate("Unknown language.", "en") in page.described_by(group)
    assert page.find("a", href="#field-default_language")
    page.assert_in_page_links_land()


def test_a_wrong_sign_in_is_a_problem_of_no_field(client, owner):
    response = login(client, OWNER_EMAIL, "not-the-password")
    assert response.status_code == 401
    page = Page(response.text)
    summary = page.find(cls="problems", role="alert")
    assert len(summary) == 1 and i18n.translate("Wrong email or password.", "en") in summary[0].text
    assert not [link for link in page.find("a") if (link.attrs.get("href") or "").startswith("#field-")]
    for name in ("email", "password"):
        assert "aria-invalid" not in page.field_named(name).attrs, name
    assert page.field_named("email").attrs.get("value") == OWNER_EMAIL


def test_problems_are_translated_at_the_field_and_in_the_summary(client):
    response = setup_post(client, password="short", language="cs")
    page = Page(response.text)
    czech = i18n.translate_with(SHORT_PASSWORD, "cs", min=accounts.MIN_PASSWORD_LENGTH)
    assert czech != i18n.translate_with(SHORT_PASSWORD, "en", min=accounts.MIN_PASSWORD_LENGTH)
    assert czech in page.described_by(page.field_named("password"))
    assert czech in page.find("a", href="#field-password")[0].text


# --- typed values come back -----------------------------------------------------------------------

def test_typed_values_come_back_after_a_problem(client):
    response = setup_post(client, password="short", name="Olivia <O'Brien>", email="olivia@example.com")
    assert response.status_code == 422
    page = Page(response.text)
    assert page.field_named("name").attrs.get("value") == "Olivia <O'Brien>"
    assert page.field_named("email").attrs.get("value") == "olivia@example.com"
    assert "value" not in page.field_named("password").attrs  # a password is never written into a page
    assert "<O'Brien>" not in response.text  # escaped


# --- the toast after a save -----------------------------------------------------------------------

@pytest.mark.parametrize(("language", "text"), [("en", "Language saved."), ("cs", "Jazyk uložen.")])
def test_a_saved_language_shows_a_toast(client, owner, language, text):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert client.put("/api/v1/me/language", json={"language": language}, headers=API).status_code == 200
    toasts = Page(client.get("/account?saved=language").text).toasts()
    assert len(toasts) == 1
    assert toasts[0].attrs.get("role") == "status"
    assert text in toasts[0].text


@pytest.mark.parametrize(("code", "path"), [("language", "/account"), ("password", "/account"),
                                            ("theme", "/account"), ("interface", "/settings")])
def test_every_saved_code_has_its_message_in_both_languages(client, owner, code, path):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for language in ("en", "cs"):
        client.put("/api/v1/me/language", json={"language": language}, headers=API)
        toasts = Page(client.get(f"{path}?saved={code}").text).toasts()
        assert len(toasts) == 1, (code, language)
        assert i18n.translate(forms.SAVED_MESSAGES[code], language) in toasts[0].text, (code, language)
    assert i18n.translate(forms.SAVED_MESSAGES[code], "cs") != forms.SAVED_MESSAGES[code]


@pytest.mark.parametrize("value", ["nonsense", "", "LANGUAGE", "<script>alert(1)</script>"])
def test_an_unknown_saved_code_shows_no_toast(client, owner, value):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.get("/account", params={"saved": value})
    assert response.status_code == 200
    assert Page(response.text).toasts() == []
    assert "<script>alert(1)" not in response.text


def _rule(css: str, selector: str) -> str:
    """The declarations of the top-level rule (at the start of a line) whose selector list is
    exactly `selector`."""
    found = re.findall(r"^" + re.escape(selector) + r"\s*{([^}]*)}", css, re.MULTILINE)
    assert len(found) == 1, f"{len(found)} rules for {selector}"
    return found[0]


@pytest.mark.parametrize("path", ["/account?saved=theme", "/settings?saved=interface", "/?saved=language"])
def test_without_javascript_a_toast_stands_in_the_page_above_the_heading(client, owner, path):
    """Without JavaScript nothing takes a toast away, so it must not cover anything: it stands
    in the content, before the heading (noscript.css keeps it there)."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    page = Page(client.get(path).text)
    order = [e for e in page.elements if e.attrs.get("id") == "content" or e.tag == "h1" or "toast" in e.classes()]
    assert [e.tag for e in order] == ["main", "div", "h1"], path


def test_a_toast_floats_from_the_first_paint_and_stands_in_the_page_without_javascript():
    """The style sheet floats the toast from the start, so nothing jumps when app.js runs; only
    without JavaScript does noscript.css (linked in <noscript>) put it in the page, where it
    covers nothing. Nothing switches a class for it."""
    css = APP_CSS.read_text(encoding="utf-8")
    assert "position: fixed" in _rule(css, ".toast") and "box-shadow" in _rule(css, ".toast")
    assert "is-floating" not in css and "is-floating" not in APP_JS.read_text(encoding="utf-8")
    noscript = NOSCRIPT_CSS.read_text(encoding="utf-8")
    assert noscript.splitlines()[0] == "/* SPDX-License-Identifier: AGPL-3.0-or-later */"
    in_page = _rule(noscript, ".toast, .shell .toast")
    for declaration in ("position: static", "box-shadow: none", "animation: none"):
        assert declaration in in_page, declaration


def test_every_page_links_noscript_css_only_for_browsers_without_javascript(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for path in ("/", "/account?saved=theme", "/settings"):
        head = re.sub(r"\?v=[0-9a-f]{12}", "", client.get(path).text.split("</head>", 1)[0])  # versions: plan 52
        assert re.findall(r"<noscript>(.*?)</noscript>", head, re.DOTALL) == \
            ['<link rel="stylesheet" href="/static/css/noscript.css">'], path
        assert head.index("/static/css/app.css") < head.index("/static/css/noscript.css"), path  # it overrides
    assert client.get("/static/css/noscript.css").status_code == 200


def test_the_saves_send_known_codes(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/account")
    with client.app.state.database.session() as db:  # another sign-in of the account, for Sign out everywhere else
        web_sessions.create_session(db, db.get(User, owner[0].id), max_age=timedelta(hours=1))
    targets = [client.post("/account/language", data={"csrf_token": token, "language": "en"}),
               client.post("/account/sessions/end-others", data={"csrf_token": token}),  # the owner, 13. 12.
               client.post(f"/account/sessions/{another_sign_in(client, owner[0].id)[0]}/end", data={"csrf_token": token}),  # plan 86
               client.post("/account/theme", data={"csrf_token": token, "theme": "dark"}),
               client.post("/account/sidebar", data={"csrf_token": token, "sidebar": "folded"}),  # plan 51
               client.post("/account/motion", data={"csrf_token": token, "motion": "off"}),  # the owner, 7. 12.
               client.post("/account/backdrop", data={"csrf_token": token, "backdrop": "calm"}),
               client.post("/settings/interface", data={"csrf_token": token, "default_language": "en"}),
               client.post("/account/password", data={"csrf_token": token, "current_password": OWNER_PASSWORD,
                                                       "new_password": "brand-new-password"})]
    codes = []
    for response in targets:
        assert response.status_code == 303
        codes.append(re.search(r"[?&]saved=([^&#]+)", response.headers["location"]).group(1))
    # The saves of workflows and projects send theirs too, and "nothing_changed" when they change
    # nothing (tests/test_workflow_pages.py, tests/test_overview_pages.py).
    # So do the sections of Settings (Log, Updates and Sign-in too) and the API keys of My account
    # (tests/test_settings_*.py, tests/test_my_account_keys.py).
    assert sorted(codes) == sorted(code for code in forms.SAVED_MESSAGES
                                   if not code.startswith(("workflow_", "project_", "user_", "own_", "group_", "api_",
                                                           "log_", "update_", "trash_", "files_", "sign_in_", "email_", "password_", "provider_",
                                                           "run_", "switches_", "time_zone_", "runs_saved",
                                                           "credential_", "secret_store_", "backups_", "task_",
                                                           "notification_", "variable_", "oauth_",
                                                           "database_", "custom_step_"))  # their own tests (database_:
                                                           # test_db_pool, custom_step_: test_custom_steps_page)
                                   and code != forms.NOTHING_CHANGED)


def test_saved_message_reads_only_known_codes():
    def request(query: bytes) -> Request:
        return Request({"type": "http", "method": "GET", "path": "/", "query_string": query, "headers": []})

    assert set(forms.SAVED_MESSAGES) == {"user_invited", "password_link_sent", "password_set_from_link",
                                         "language", "password", "other_sessions_ended", "session_ended", "theme", "sidebar", "motion",
                                         "backdrop", "interface", "database_pool", "custom_step_installed",
                                         "custom_step_deleted", "custom_step_draft_deleted", "run_started", "run_canceled", "run_stopping", "run_ended", "switches_saved", "time_zone_saved", "runs_saved",
                                         "workflow_created",
                                         "workflow_saved", "workflow_duplicated", "workflow_moved", "workflow_deleted",
                                         "project_created", "project_saved", "project_deleted", "nothing_changed",
                                         "project_member_added", "project_member_role_changed",
                                         "variable_created", "variable_saved", "variable_deleted",  # plan 36
                                         "credential_created", "credential_saved", "credential_deleted", "credential_deleted_left_in_vault",
                                         "credential_saved_left_in_vault", "secret_store_created", "secret_store_saved",
                                         "secret_store_deleted", "credential_moved", "credential_moved_left_in_vault",
                                         "credential_place_saved", "credential_place_gone",  # the owner, 7. 12.
                                         "sign_in_saved_local_on", "provider_deleted_local_on",  # plan 68
                                         "credential_shared", "credential_unshared",
                                         "project_member_removed", "project_left", "workflow_member_added",
                                         "workflow_member_role_changed", "workflow_member_removed",
                                         "user_created", "user_role_changed", "user_password_set", "user_disabled",
                                         "user_disabled_left", "user_enabled", "user_deleted",
                                         "user_deleted_left", "user_api_keys_saved", "own_role_changed",
                                         "group_created", "group_saved", "group_deleted", "group_member_added",
                                         "group_member_removed", "group_admin_saved", "group_left", "api_key_rights_saved", "api_key_disabled",
                                         "api_key_enabled", "api_key_revoked", "api_limit_saved",
                                         "own_key_revoked", "log_rotation_saved", "log_rotated", "log_rotation_started", "log_not_rotated", "log_shipping_saved", "log_shipping_tested", "oauth_connected", "update_checked",
                                         "sign_in_saved", "email_saved", "email_tested", "email_turned_off", "provider_saved", "provider_deleted",
                                         "update_repository_saved", "update_daily_saved", "own_key_rights_saved",
                                         "trash_restored", "trash_purged", "files_deleted", "trash_retention_saved",
                                         "backups_saved", "backups_place_saved", "backups_place_works", "task_started", "task_busy", "task_saved",
                                         "notification_channel_saved", "notification_test_sent",
                                         "notification_event_saved", "notification_texts_reset"}  # plans 30, 31
    assert forms.saved_message(request(b"saved=language")) == forms.SAVED_MESSAGES["language"] == "Language saved."
    for query in (b"", b"saved=", b"saved=nonsense", b"saved=%3Cscript%3E", b"other=language"):
        assert forms.saved_message(request(query)) is None, query


def test_problems_by_field_groups_the_messages_of_each_field():
    problems = [forms.Problem("a", field="email"), forms.Problem("b"), forms.Problem("c", field="email"),
                forms.Problem("d", field="password")]
    assert forms.problems_by_field(problems) == {"email": [problems[0], problems[2]], "password": [problems[3]]}
    assert forms.problems_by_field([]) == {} and forms.problems_by_field(None) == {}
    assert forms.Problem("x") == forms.Problem("x", field=None) == forms.Problem("x", field=None, values={})
    with pytest.raises(AttributeError):
        forms.Problem("x").message = "y"  # frozen


def test_a_problem_fills_its_own_placeholder_values():
    """{max} is 100 for the name of a project and 200 for a workflow's: a problem's own values
    win over the shared ones (PROBLEM_VALUES), which fill the rest."""
    key = "The name can have at most {max} characters.#of a project or workflow"
    assert forms.problem_text(key, {"max": 100}) == "The name can have at most 100 characters."
    assert forms.problem_text(key) == f"The name can have at most {forms.PROBLEM_VALUES['max']} characters."
    assert forms.problem_text(SHORT_PASSWORD, {"max": 1}) == \
        f"Password must have at least {accounts.MIN_PASSWORD_LENGTH} characters."
    page = Page(render('{% from "_macros.html" import field %}{{ field("name", "Name", problems=problems) }}'
                       '{% include "_problems.html" %}', problems=[forms.Problem(key, "name", {"max": 100})]))
    assert "The name can have at most 100 characters." in page.described_by(page.field_named("name"))
    assert [" ".join(link.text.split()) for link in page.find("a", href="#field-name")] == \
        ["The name can have at most 100 characters."]


def test_the_problems_of_a_refused_change_become_problems_of_the_form():
    """The domain names its own fields; a form may call them otherwise (project_name), and a
    problem of the change as a whole stays without a field."""
    from flowyard.projects import FieldProblem, Invalid

    refused = Invalid([FieldProblem("name", "Too long {max}.", {"max": 100}), FieldProblem("color", "Odd."),
                       FieldProblem(None, "Whole.")])
    assert forms.problems_of(refused) == [forms.Problem("Too long {max}.", "name", {"max": 100}),
                                          forms.Problem("Odd.", "color"), forms.Problem("Whole.")]
    assert forms.problems_of(refused, {"name": "project_name"}) == [
        forms.Problem("Too long {max}.", "project_name", {"max": 100}), forms.Problem("Odd.", "color"),
        forms.Problem("Whole.")]


# --- the macros -----------------------------------------------------------------------------------

def test_tabs_with_one_tab_draw_the_current_link_and_a_select_for_phones():
    page = Page(render('{% from "_macros.html" import tabs %}{{ tabs([("interface", "Interface")], "interface") }}'))
    links = page.find("a")
    assert len(links) == 1
    assert links[0].attrs.get("aria-current") == "page" and links[0].text.strip() == "Interface"
    assert links[0].attrs.get("href") == "?section=interface"
    selects = page.find("select")
    assert len(selects) == 1 and selects[0].attrs.get("name") == "section"
    options = page.find("option")
    assert [(o.attrs.get("value"), "selected" in o.attrs, o.text) for o in options] == [("interface", True, "Interface")]
    label = page.find("label", **{"for": selects[0].attrs.get("id")})
    assert len(label) == 1 and label[0].text.strip() == "Section"
    form = page.find("form")
    assert len(form) == 1 and form[0].attrs.get("method") == "get"


def test_the_section_select_goes_only_with_its_go_button():
    """Choosing a section does not open it by itself (WCAG 3.2.2: an arrow key on the select would
    send a keyboard user away at once): the Go button does, with JavaScript as without it."""
    html = render('{% from "_macros.html" import tabs %}'
                  '{{ tabs([("interface", "Interface"), ("accounts", "Accounts")], "accounts", action="/settings") }}')
    page = Page(html)
    assert [(a.attrs.get("href"), a.attrs.get("aria-current")) for a in page.find("a")] == \
        [("/settings?section=interface", None), ("/settings?section=accounts", "page")]
    assert page.find("form")[0].attrs.get("action") == "/settings"
    assert "<noscript>" not in html  # the button is always there
    form = re.search(r'<form class="tabs-select"[^>]*>(.*?)</form>', html, re.DOTALL)
    buttons = Page(form.group(1)).find("button", type="submit")
    assert len(buttons) == 1 and buttons[0].text.strip() == "Go"
    source = APP_JS.read_text(encoding="utf-8")
    assert "submit(" not in source and '"change"' not in source


def test_field_macro_ties_the_label_hint_and_error_to_the_input():
    problems = [forms.Problem("Enter a name.", field="name"), forms.Problem("Other.", field="email")]
    page = Page(render('{% from "_macros.html" import field %}'
                       '{{ field("name", "Name", value="Ann", hint="Shown to others.", problems=problems, '
                       'required=true, maxlength=200, autofocus=false) }}', problems=problems))
    name = page.field_named("name")
    assert (name.attrs.get("id"), name.attrs.get("type"), name.attrs.get("value")) == ("field-name", "text", "Ann")
    assert name.attrs.get("aria-invalid") == "true"
    assert "required" in name.attrs and name.attrs.get("maxlength") == "200" and "autofocus" not in name.attrs
    assert page.find("label", **{"for": "field-name"})[0].text.strip() == "Name"
    described = page.described_by(name)
    assert "Enter a name." in described and "Shown to others." in described and "Other." not in described


def test_field_macro_without_problems_or_hint_points_nowhere():
    page = Page(render('{% from "_macros.html" import field %}{{ field("email", "Email", type="email") }}'))
    email = page.field_named("email")
    assert "aria-invalid" not in email.attrs and "aria-describedby" not in email.attrs
    assert email.attrs.get("type") == "email"


def test_field_macro_never_writes_a_password_and_escapes_everything():
    html = render('{% from "_macros.html" import field %}'
                  '{{ field("password", label, type="password", value="secret-value", hint=label) }}'
                  '{{ field("name", label, value=label) }}', label='"><script>x()</script>')
    assert "secret-value" not in html
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_select_field_macro_marks_the_choice_and_the_problem():
    problems = [forms.Problem("Unknown language.", field="language")]
    page = Page(render('{% from "_macros.html" import select_field %}'
                       '{{ select_field("language", "Language", [("cs", "Čeština"), ("en", "English")], "en", '
                       'hint="For everyone.", problems=problems) }}', problems=problems))
    select = page.field_named("language")
    assert select.tag == "select" and select.attrs.get("id") == "field-language"
    assert [(o.attrs.get("value"), "selected" in o.attrs) for o in page.find("option")] == [("cs", False),
                                                                                           ("en", True)]
    assert select.attrs.get("aria-invalid") == "true"
    assert "Unknown language." in page.described_by(select) and "For everyone." in page.described_by(select)


def test_radio_cards_macro_is_a_named_radio_group():
    options = [("dark", "Dark", "Easy on the eyes."), ("light", "Light", "For bright rooms.")]
    page = Page(render('{% from "_macros.html" import radio_cards %}'
                       '{{ radio_cards("theme", "Theme", options, "light") }}', options=options))
    group = page.find(role="radiogroup")
    assert len(group) == 1 and group[0].attrs.get("id") == "field-theme"
    # The summary's link #field-theme lands on the group and moves the focus there (not in Tab's way).
    assert group[0].attrs.get("tabindex") == "-1"
    label = page.by_id(group[0].attrs.get("aria-labelledby"))
    assert label is not None and label.text.strip() == "Theme"
    cards = page.find("label", cls="radio-card")
    assert len(cards) == 2
    radios = page.find("input", type="radio", name="theme")
    assert [(r.attrs.get("value"), "checked" in r.attrs) for r in radios] == [("dark", False), ("light", True)]
    for card, (_, title, description) in zip(cards, options):
        assert title in card.text and description in card.text


def test_radio_cards_macro_takes_pairs_and_can_hide_its_label():
    """(value, title) pairs, e.g. ui_languages.items(), make cards without a description. A
    card that names the choice in its heading hides the label from sight, not from readers."""
    page = Page(render('{% from "_macros.html" import radio_cards %}'
                       '{{ radio_cards("language", "Language", [("cs", "Čeština"), ("en", "English", None)], "en", '
                       'label_hidden=true) }}'))
    assert [(r.attrs.get("value"), "checked" in r.attrs) for r in page.find("input", type="radio")] == \
        [("cs", False), ("en", True)]
    assert texts(page.find(cls="radio-card-title")) == ["Čeština", "English"]
    assert not page.find(cls="radio-card-description")
    label = page.by_id("field-language-label")
    assert label is not None and "sr-only" in label.classes() and label.text.strip() == "Language"
    shown = Page(render('{% from "_macros.html" import radio_cards %}{{ radio_cards("x", "X", [("a", "A")], "a") }}'))
    assert "sr-only" not in shown.by_id("field-x-label").classes()


def test_radio_cards_macro_shows_its_problem():
    problems = [forms.Problem("Unknown theme.", field="theme")]
    page = Page(render('{% from "_macros.html" import radio_cards %}'
                       '{{ radio_cards("theme", "Theme", [("dark", "Dark", None)], "dark", problems=problems) }}',
                       problems=problems))
    group = page.find(role="radiogroup")[0]
    assert group.attrs.get("aria-invalid") == "true" and "Unknown theme." in page.described_by(group)


@pytest.mark.parametrize(("level", "role"), [("success", "status"), ("info", "status"), ("error", "alert")])
def test_toast_macro(level, role):
    html = render('{% from "_macros.html" import toast %}{{ toast(message, level) }}', message="<b>Done</b>",
                  level=level)
    page = Page(html)
    toast = page.toasts()
    assert len(toast) == 1
    assert (toast[0].attrs.get("role"), toast[0].attrs.get("data-level")) == (role, level)
    assert "<b>Done</b>" in toast[0].text and not page.find("b")  # the text, escaped
    close = page.find("button", type="button")
    # The cross needs JavaScript, so it stays hidden until app.js shows it: without JavaScript
    # the toast simply stays.
    assert len(close) == 1 and "hidden" in close[0].attrs and "data-toast-close" in close[0].attrs
    assert close[0].attrs.get("aria-label") == "Close"
    # Screen readers announce a live region when it changes, not when the page loads with it, so
    # an empty one follows the toast and app.js fills it with the toast's words.
    regions = [e for e in page.elements if "data-toast-announce" in e.attrs]
    assert len(regions) == 1 and regions[0].attrs.get("role") == role and regions[0].text == ""
    assert "sr-only" in regions[0].classes()
    assert re.search(r"</button>\s*</div>\s*<div class=\"sr-only\"[^>]*data-toast-announce", html)  # after it


# --- app.js --------------------------------------------------------------------------------------

def test_every_page_loads_app_js_deferred(client):
    def scripts(path):
        return [(re.sub(r"\?v=[0-9a-f]{12}$", "", s.attrs.get("src") or ""), "defer" in s.attrs)
                for s in Page(client.get(path).text).find("script")]

    expected = [("/static/js/app.js", True)]
    assert scripts("/setup") == expected
    with client.app.state.database.session() as session:
        accounts.create_first_admin(session, email=OWNER_EMAIL, name="Olivia", password=OWNER_PASSWORD)
    assert scripts("/login") == scripts("/no-such-page") == expected
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for path in ("/account", "/settings", "/no-such-page", "/projects"):
        assert scripts(path) == expected, path
    # The pages with a list of workflows add the script that redraws it (tests/test_overview_pages.py).
    assert scripts("/") == [*expected, ("/static/js/overview.js", True)]


def test_app_js_is_served_and_binds_the_hooks_the_macros_draw(client):
    response = client.get("/static/js/app.js")
    assert response.status_code == 200 and "javascript" in response.headers["content-type"]
    source = APP_JS.read_text(encoding="utf-8")
    assert source.splitlines()[0] == "// SPDX-License-Identifier: AGPL-3.0-or-later"
    for hook in ("data-toast", "data-toast-close", "data-level", "data-toast-announce"):
        assert hook in source, hook
    # Closing the toast hands the focus to the content (<main id="content" tabindex="-1">), and
    # the address forgets ?saved=, so a reload does not show the toast again.
    assert 'getElementById("content")' in source and ".focus(" in source
    assert "history.replaceState" in source and 'delete("saved")' in source
    assert "6000" in source  # a success toast goes after 6 s
    assert "import " not in source and "eval(" not in source and "innerHTML" not in source


def test_app_js_keeps_the_place_of_a_post_form_on_a_signed_in_page():
    """A POST form of a signed-in page (body.shell) answers with the page where it was: app.js
    remembers the position in sessionStorage on submit and restores it on the next load of the
    same path. The browser walk-through checks the
    behaviour itself (tests/browser/walkthrough.py)."""
    source = APP_JS.read_text(encoding="utf-8")
    for hook in ('"submit"', "sessionStorage", "scrollY", "scrollTo(", '"shell"'):
        assert hook in source, hook


def page_of(client, path: str, status: int = 200) -> Page:
    response = client.get(path)
    assert response.status_code == status, (path, response.status_code)
    return Page(response.text)


def texts(elements) -> list[str]:
    return [" ".join(element.text.split()) for element in elements]


def rows_of(page: Page, cls: str) -> list[list[str]]:
    """The rows of a table that have the class, each as the texts of its cells."""
    return [texts(cell for cell in page.find("td") if cell.inside("tr") is row) for row in page.find("tr", cls=cls)]
