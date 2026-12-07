# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each user's theme: dark by default, light only once the user chooses it, and every page
before sign-in dark (users.theme, POST /account/theme, PUT /api/v1/me/theme)."""
import re
from types import SimpleNamespace

from sqlalchemy import select

from flowyard import i18n
from flowyard.models import AuditEvent, User
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login

API = {"X-Flowyard": "1"}
HTML_THEME = re.compile(r'<html\b[^>]*\bdata-theme="([^"]*)"')
UNKNOWN_THEME = "Unknown theme."


def page_theme(response) -> str | None:
    """The data-theme of the page's <html> element (None if it has none)."""
    found = HTML_THEME.findall(response.text)
    assert len(found) <= 1, "one <html> element"
    return found[0] if found else None


def choose(client, theme: str | None, next_path: str | None = None):
    """The theme form as a browser sends it (a field left out when None)."""
    data = {"csrf_token": form_token(client, "/account")}
    if theme is not None:
        data["theme"] = theme
    if next_path is not None:
        data["next"] = next_path
    return client.post("/account/theme", data=data)


def stored_theme(client) -> str | None:
    with client.app.state.database.session() as session:
        return session.scalar(select(User.theme).where(User.email == OWNER_EMAIL))


def theme_events(client) -> list[dict]:
    with client.app.state.database.session() as session:
        return list(session.scalars(select(AuditEvent.details).where(AuditEvent.action == "user.theme_changed")
                                    .order_by(AuditEvent.id)))


def test_new_user_gets_dark(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    assert page_theme(client.get("/account")) == "dark"
    assert stored_theme(client) is None


def test_light_after_choosing_it(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = choose(client, "light")
    assert response.status_code == 303
    assert response.headers["location"] == "/account?saved=theme"
    for path in ("/account", "/", "/settings", "/no-such-page"):
        assert page_theme(client.get(path)) == "light", path
    assert stored_theme(client) == "light"
    assert theme_events(client) == [{"from": None, "to": "light"}]
    with client.app.state.database.session() as session:
        event = session.scalars(select(AuditEvent).where(AuditEvent.action == "user.theme_changed")).one()
    assert (event.actor_id, event.target_type, event.target_id) == (owner[0].id, "user", str(owner[0].id))


def test_dark_again_after_choosing_it(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    choose(client, "light")
    assert choose(client, "dark").status_code == 303
    assert page_theme(client.get("/account")) == "dark"
    assert stored_theme(client) == "dark"
    assert theme_events(client) == [{"from": None, "to": "light"}, {"from": "light", "to": "dark"}]


def test_saving_the_same_theme_again_records_nothing(client, owner):
    """The theme card saved unchanged, the switch or the API sending the stored theme: no
    write and no audit record (the toast still says it is saved)."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    choose(client, "light")
    response = choose(client, "light")
    assert (response.status_code, response.headers["location"]) == (303, "/account?saved=theme")
    assert client.put("/api/v1/me/theme", json={"theme": "light"}, headers=API).json()["theme"] == "light"
    assert stored_theme(client) == "light"
    assert theme_events(client) == [{"from": None, "to": "light"}]
    client.put("/api/v1/me/theme", json={"theme": None}, headers=API)
    client.put("/api/v1/me/theme", json={"theme": None}, headers=API)
    assert theme_events(client) == [{"from": None, "to": "light"}, {"from": "light", "to": None}]


def test_anonymous_pages_are_always_dark(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    choose(client, "light")
    response = client.post("/logout", data={"csrf_token": form_token(client, "/account")})
    assert response.headers["location"] == "/login"
    for path in ("/login", "/no-such-page"):
        assert page_theme(client.get(path)) == "dark", path
    # Signing in again: the very first page is light, already in its HTML (nothing flickers).
    response = login(client, OWNER_EMAIL, OWNER_PASSWORD, "/account")
    assert response.headers["location"] == "/account"
    assert page_theme(client.get("/account")) == "light"


def test_quick_switch_returns_to_next(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = choose(client, "light", "/settings")
    assert (response.status_code, response.headers["location"]) == (303, "/settings")
    assert stored_theme(client) == "light"
    for foreign in ("https://cizi.example", "//cizi.example", "/\\cizi.example"):
        response = choose(client, "dark", foreign)
        assert (response.status_code, response.headers["location"]) == (303, "/"), foreign
    assert stored_theme(client) == "dark"  # a foreign next only changes where the answer leads


def test_invalid_theme_is_refused(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for theme in ("blue", None, "", "LIGHT", "light "):
        for next_path in (None, "/settings", "https://cizi.example"):
            response = choose(client, theme, next_path)
            assert response.status_code == 422, (theme, next_path)
            assert i18n.translate(UNKNOWN_THEME, "en") in response.text
            assert 'action="/account/language"' in response.text  # the My account page
    assert stored_theme(client) is None
    assert theme_events(client) == []


def test_invalid_theme_message_is_translated(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    client.put("/api/v1/me/language", json={"language": "cs"}, headers=API)
    response = choose(client, "blue")
    assert response.status_code == 422
    assert i18n.translate(UNKNOWN_THEME, "cs") != UNKNOWN_THEME
    assert i18n.translate(UNKNOWN_THEME, "cs") in response.text


def test_api_theme(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    me = client.get("/api/v1/me").json()
    assert (me["theme"], me["effective_theme"]) == (None, "dark")
    me = client.put("/api/v1/me/theme", json={"theme": "light"}, headers=API).json()
    assert (me["theme"], me["effective_theme"]) == ("light", "light")
    assert client.get("/api/v1/me").json()["effective_theme"] == "light"
    assert page_theme(client.get("/account")) == "light"
    me = client.put("/api/v1/me/theme", json={"theme": None}, headers=API).json()
    assert (me["theme"], me["effective_theme"]) == (None, "dark")
    assert page_theme(client.get("/account")) == "dark"
    for body in ({"theme": "blue"}, {"theme": ""}, {"theme": 1}, {}):
        assert client.put("/api/v1/me/theme", json=body, headers=API).status_code == 422, body
    assert stored_theme(client) is None
    assert theme_events(client) == [{"from": None, "to": "light"}, {"from": "light", "to": None}]


def test_theme_needs_csrf(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    for data in ({"theme": "light"}, {"theme": "light", "csrf_token": "forged"}):
        assert client.post("/account/theme", data=data).status_code == 403
    assert client.put("/api/v1/me/theme", json={"theme": "light"}).status_code == 403  # no X-Flowyard
    assert stored_theme(client) is None
    assert theme_events(client) == []


def test_theme_needs_sign_in(client, owner):
    response = client.post("/account/theme", data={"theme": "light"})
    assert response.status_code == 303 and response.headers["location"].startswith("/login")
    assert client.put("/api/v1/me/theme", json={"theme": "light"}, headers=API).status_code == 401
    assert stored_theme(client) is None


def test_theme_of_reads_the_viewer():
    from flowyard.web.base import theme_of

    def request(viewer):
        return SimpleNamespace(state=SimpleNamespace(viewer=viewer))

    assert theme_of(request({"id": 1, "theme": "light"})) == "light"
    for viewer in (None, {"id": 1, "theme": None}, {"id": 1, "theme": "dark"}, {"id": 1, "theme": "blue"}):
        assert theme_of(request(viewer)) == "dark", viewer
