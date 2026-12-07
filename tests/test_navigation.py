# SPDX-License-Identifier: AGPL-3.0-or-later
"""The main menu is data (flowyard.web.navigation): it shows only the pages a user may open,
and every page it shows opens for that user."""
import pytest

from flowyard import accounts, i18n
from flowyard.models import INSTANCE_ROLES, User
from flowyard.web import navigation
from tests.conftest import sign_in_cookie


def viewer(role: str) -> dict:
    """A viewer as SessionMiddleware puts it into request.state."""
    return {"id": 1, "email": "ann@example.com", "name": "Ann", "instance_role": role, "theme": None}


def keys(items) -> list[str]:
    return [item.key for item in items]


def test_nobody_signed_in_has_no_menu():
    assert navigation.menu_for(None) == []


def test_member_sees_only_the_overview():
    assert keys(navigation.menu_for(viewer("member"))) == ["overview", "insights", "credentials", "groups"]


def test_an_admin_also_sees_settings():
    assert keys(navigation.menu_for(viewer("admin"))) == ["overview", "insights", "credentials", "groups", "custom-steps", "settings"]


def test_an_unknown_role_sees_only_what_everyone_sees():
    assert keys(navigation.menu_for(viewer("auditor"))) == ["overview", "insights", "credentials", "groups"]


def test_the_menu_items():
    assert [(item.key, item.href, item.icon, item.roles) for item in navigation.MENU] == [
        ("overview", "/", "overview", None), ("insights", "/insights", "chart", None),
        ("credentials", "/credentials", "key", None),
        ("groups", "/groups", "users", None),  # plan 28d
        ("custom-steps", "/custom-steps", "puzzle", None), ("settings", "/settings", "settings", ("admin",))]
    assert navigation.MENU[0].label == "Overview"
    for item in navigation.MENU:
        assert item.label in i18n.TRANSLATIONS["en"], item.label  # a translation key (N_)


def _make_user(client, role: str) -> int:
    with client.app.state.database.session() as session:
        user = User(email=f"{role}-menu@example.com", name=role.title(), instance_role=role,
                    password_hash=accounts.hash_password("a-long-password-1"))
        session.add(user)
        session.flush()
        return user.id


@pytest.mark.parametrize("role", INSTANCE_ROLES)
def test_every_item_opens_for_whom_it_shows(client, owner, role):
    """Shown: the page answers 200. Not shown: the page refuses (403), so the menu and the
    route's own rule agree both ways."""
    user_id = _make_user(client, role)
    sign_in_cookie(client, user_id)
    shown = navigation.menu_for(viewer(role))
    assert shown
    for item in navigation.MENU:
        expected = 200 if item in shown else 403
        assert client.get(item.href).status_code == expected, (role, item.href)


def test_the_side_panel_shows_at_most_twelve_projects():
    assert navigation.PANEL_PROJECTS == 12


@pytest.mark.parametrize(("method", "section", "here", "expected"), [
    ("GET", "project", None, "/projects/7?q=x"), ("POST", "project", "/projects/7?q=x", "/projects/7?q=x"),
    ("POST", "overview", None, "/"), ("POST", "account", None, "/account")])
def test_the_theme_switch_of_a_refused_form_goes_to_the_page_it_drew(method, section, here, expected):
    """A refused form of a project or workflow is drawn at an address that only takes POST: the
    page passes the address of what it shows (`here`), and the switch goes there."""
    from starlette.requests import Request

    request = Request({"type": "http", "method": method, "path": "/projects/7",
                       "query_string": b"q=x&saved=project_saved", "headers": []})
    assert navigation.return_path(request, section, here) == expected


def test_custom_steps_in_the_menu_follow_their_rights(monkeypatch):
    """Review of plan 60, M6: opening making to members later is a change of custom_steps.rights alone; the menu asks
    there, not the roles itself."""
    from flowyard.custom_steps import rights

    member = {"instance_role": "member"}
    assert "custom-steps" not in keys(navigation.menu_for(member))
    monkeypatch.setattr(rights, "may_make_role", lambda role: True)
    assert "custom-steps" in keys(navigation.menu_for(member))
