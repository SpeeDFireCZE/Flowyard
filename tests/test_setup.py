# SPDX-License-Identifier: AGPL-3.0-or-later
"""Creating the first owner of an instance."""
import threading

import pytest
from sqlalchemy import func, select

from flowyard import accounts, i18n, instance_settings
from flowyard.models import AuditEvent, User
from tests.conftest import form_token

PASSWORD = "correct-horse-battery"


def create(database, email="Owner@Example.com", password=PASSWORD):
    with database.session() as session:
        return accounts.create_first_admin(session, email=email, name=" Olivia ", password=password, language="cs")


def test_needs_setup_until_first_owner(database):
    with database.session() as session:
        assert accounts.needs_setup(session) is True
    create(database)
    with database.session() as session:
        assert accounts.needs_setup(session) is False
        owner = session.scalar(select(User))
    assert (owner.email, owner.name, owner.instance_role, owner.auth_source, owner.language) == \
        ("owner@example.com", "Olivia", "admin", "local", "cs")
    assert accounts.verify_password(PASSWORD, owner.password_hash)


def test_setup_only_once(database):
    create(database)
    with pytest.raises(accounts.SetupAlreadyDone):
        create(database, email="second@example.com")


def test_setup_rejects_short_password(database):
    with pytest.raises(ValueError) as err:
        create(database, password="short")
    assert str(err.value) == "Password must have at least {min} characters."


def test_setup_rejects_invalid_email(database):
    with pytest.raises(ValueError) as err:
        create(database, email="not-an-address")
    assert str(err.value) == "Enter a valid email address."


def test_concurrent_setup_creates_one_owner(database):
    outcomes = []

    def run(email):
        try:
            create(database, email=email)
            outcomes.append("created")
        except accounts.SetupAlreadyDone:
            outcomes.append("refused")

    threads = [threading.Thread(target=run, args=(f"owner{i}@example.com",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(outcomes) == ["created", "refused"]
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1


def test_setup_rejects_too_long_name(database):
    with pytest.raises(ValueError) as err:
        with database.session() as session:
            accounts.create_first_admin(session, email="o@example.com", name="N" * 201, password=PASSWORD,
                                        language=None)
    assert str(err.value) == "The name can have at most {max} characters."


def test_setup_page_shows_too_long_name(client):
    response = client.post("/setup", data={"csrf_token": form_token(client, "/setup"), "email": "o@example.com",
                                           "name": "N" * 300, "password": PASSWORD})
    assert response.status_code == 422
    assert i18n.translate_with("The name can have at most {max} characters.", "en", max=200) in response.text


def _setup_form(client, **values):
    return {"csrf_token": form_token(client, "/setup"), "email": "o@example.com", "name": "Olivia",
            "password": PASSWORD, **values}


def _stored_language(client):
    with client.app.state.database.session() as session:
        return instance_settings.stored_default_language(session)


def test_setup_page_is_english_with_english_preselected_whatever_the_browser_asks(client):
    """English is the default; the browser's Accept-Language picks nothing. Every language is
    offered under its own name."""
    for headers in ({"Accept-Language": "cs-CZ,cs;q=0.9"}, {}):
        page = client.get("/setup", headers=headers).text
        assert '<html lang="en"' in page
        assert "<h1>Create the first account</h1>" in page
        assert '<select name="language"' in page
        assert '<option value="cs">Čeština</option>' in page
        assert '<option value="en" selected>English</option>' in page


def test_setup_saves_the_chosen_language(client):
    response = client.post("/setup", data=_setup_form(client, language="cs"), headers={"Accept-Language": "en"})
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert _stored_language(client) == "cs"
    with client.app.state.database.session() as session:
        event = session.scalar(select(AuditEvent).where(AuditEvent.action == "settings.default_language_changed"))
        owner = session.scalar(select(User))
        assert (event.actor_id, event.details) == (owner.id, {"from": None, "to": "cs"})
    client.cookies.clear()
    page = client.get("/login", headers={"Accept-Language": "en"}).text
    assert '<html lang="cs"' in page and i18n.translate("Sign in", "cs") in page


def test_setup_errors_are_in_the_chosen_language(client):
    response = client.post("/setup", data=_setup_form(client, password="short", language="cs"),
                           headers={"Accept-Language": "en"})
    assert response.status_code == 422
    expected = i18n.translate_with("Password must have at least {min} characters.", "cs",
                                   min=accounts.MIN_PASSWORD_LENGTH)
    assert expected in response.text and '<html lang="cs"' in response.text
    assert '<option value="cs" selected>' in response.text
    assert _stored_language(client) is None


def test_setup_ignores_an_unknown_language(client):
    response = client.post("/setup", data=_setup_form(client, language="xx"), headers={"Accept-Language": "cs"})
    assert response.status_code == 303
    assert _stored_language(client) is None
