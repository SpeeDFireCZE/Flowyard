# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → interface: the instance's default language (owners and admins only)."""
from sqlalchemy import select

from flowyard import accounts, i18n, instance_settings
from flowyard.models import AuditEvent, User
from tests.conftest import OWNER_EMAIL, OWNER_PASSWORD, form_token, login


def add_member(client, email="member@example.com", password="member-password-1"):
    with client.app.state.database.session() as session:
        session.add(User(email=email, name="Member", password_hash=accounts.hash_password(password)))
    return email, password


def test_owner_sets_default_language(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/settings/interface", data={"csrf_token": form_token(client, "/settings"),
                                                        "default_language": "cs"})
    assert (response.status_code, response.headers["location"]) == (303, "/settings?section=interface&saved=interface")
    with client.app.state.database.session() as session:
        assert instance_settings.stored_default_language(session) == "cs"
    assert i18n.translate("Settings", "cs") in client.get("/settings").text


def test_unknown_default_language_rejected(client, owner):
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    response = client.post("/settings/interface", data={"csrf_token": form_token(client, "/settings"),
                                                        "default_language": "xx"})
    assert response.status_code == 422


def test_member_gets_403_on_settings(client, owner):
    email, password = add_member(client)
    login(client, email, password)
    assert client.get("/settings").status_code == 403
    response = client.post("/settings/interface", data={"csrf_token": form_token(client, "/account"),
                                                        "default_language": "cs"})
    assert response.status_code == 403
    assert '/settings"' not in client.get("/").text  # no menu link for members


def default_language_events(client) -> list[dict]:
    with client.app.state.database.session() as session:
        return list(session.scalars(select(AuditEvent.details)
                                    .where(AuditEvent.action == "settings.default_language_changed")
                                    .order_by(AuditEvent.id)))


def test_saving_the_same_default_language_again_records_nothing(client, owner):
    """The card saved unchanged - the stored language saved again - records nothing. With nothing
    stored, English is pre-checked; saving it stores English as the instance's choice (as the
    theme card stores the default dark), once."""
    login(client, OWNER_EMAIL, OWNER_PASSWORD)
    token = form_token(client, "/settings")
    for value in ("en", "en", "cs", "cs"):
        response = client.post("/settings/interface", data={"csrf_token": token, "default_language": value})
        assert (response.status_code, response.headers["location"]) == (303, "/settings?section=interface&saved=interface")
    assert default_language_events(client) == [{"from": None, "to": "en"}, {"from": "en", "to": "cs"}]
    with client.app.state.database.session() as session:
        assert instance_settings.stored_default_language(session) == "cs"
