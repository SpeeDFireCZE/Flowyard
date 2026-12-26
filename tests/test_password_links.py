# SPDX-License-Identifier: AGPL-3.0-or-later
"""Invitations and a forgotten password by email (spec 2026-12-03-flowyard-invitations-and-forgotten-password-design.md;
the owner, 3. 12.): a link to set a password, kept as its SHA-256 only, once, for 7 days (an invitation) or an hour
(a forgotten password); a forgotten password of an account from LDAP or SSO gets a message without a link, an unknown
address nothing, and the page says the same to all."""
from __future__ import annotations

import hashlib
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard import accounts, mail, password_links
from flowyard.models import AuditEvent, PasswordLink, User
from tests._world import add_user, sign_in
from tests.conftest import form_token
from tests.fakes import smtp

ORIGIN = "https://flowyard.example.com"
NEW_PASSWORD = "a-brand-new-password-1"


@pytest.fixture
def site(make_client):
    """Flowyard at ORIGIN with its admin and a mail server (the fake SMTP)."""
    smtp.RECEIVED.clear()
    server, port = smtp.start()
    client = make_client(public_origin=ORIGIN, base_url=ORIGIN)
    with client.app.state.database.session() as db:
        admin = accounts.create_first_admin(db, email="olivia@example.com", name="Olivia",
                                            password="password-of-olivia-1")
        mail.save(db, admin, {"host": "127.0.0.1", "port": str(port), "security": "none",
                              "sender": "flowyard@example.com"}, box=client.app.state.secret_box, ip=None)
        people = {"admin": admin, "mia": add_user(db, "Mia", "member")}
        people["mia"].password_hash = accounts.hash_password("old-password-of-mia")
        directory = add_user(db, "Dan", "member")
        directory.auth_source, directory.external_id, directory.email = "ldap", "uid=dan", "dan@example.com"
        people["dan"] = directory
    yield client, people
    server.shutdown()
    server.server_close()


def text_of(data: str) -> str:
    """The email's text as a mail program shows it (its long lines come quoted-printable)."""
    from email import message_from_string, policy

    return message_from_string(data, policy=policy.default).get_content()


def link_in(message: str) -> str:
    found = re.search(r"https://flowyard\.example\.com/password/set\?token=[A-Za-z0-9_-]+", text_of(message))
    assert found, message
    return found.group(0)


def test_a_link_is_kept_as_its_hash_only_and_works_once(site):
    client, people = site
    with client.app.state.database.session() as db:
        token = password_links.make(db, db.get(User, people["mia"].id), "reset", actor=None)
        row = db.scalar(select(PasswordLink))
        assert row.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in str(row.__dict__)
        assert password_links.find(db, token) is not None and password_links.find(db, token + "x") is None
    with client.app.state.database.session() as db:
        password_links.use(db, token, NEW_PASSWORD, NEW_PASSWORD, ip=None)
    with client.app.state.database.session() as db:
        assert password_links.find(db, token) is None
        assert accounts.verify_password(NEW_PASSWORD, db.get(User, people["mia"].id).password_hash)


def test_a_link_ends_in_its_time(site, monkeypatch):
    client, people = site
    with client.app.state.database.session() as db:
        token = password_links.make(db, db.get(User, people["mia"].id), "reset", actor=None)
        row = db.scalar(select(PasswordLink))
        assert row.expires_at - row.created_at == timedelta(hours=1)
        row.expires_at = row.created_at - timedelta(seconds=1)
    with client.app.state.database.session() as db:
        assert password_links.find(db, token) is None
        invite = password_links.make(db, db.get(User, people["mia"].id), "invite", actor=people["admin"])
        held = db.scalar(select(PasswordLink).where(PasswordLink.kind == "invite"))
        assert held.expires_at - held.created_at == timedelta(days=7) and password_links.find(db, invite) is not None


def test_a_new_link_ends_the_old_one(site):
    client, people = site
    with client.app.state.database.session() as db:
        first = password_links.make(db, db.get(User, people["mia"].id), "reset", actor=None)
        second = password_links.make(db, db.get(User, people["mia"].id), "reset", actor=None)
        assert password_links.find(db, first) is None and password_links.find(db, second) is not None


def test_the_forgotten_password_tells_the_kinds_of_account_apart_by_email_only(site):
    client, _people = site
    page = "/password/forgot"
    answers = []
    for address in ("mia", "dan@example.com", "nobody@example.com"):
        if address == "mia":
            with client.app.state.database.session() as db:
                address = db.scalar(select(User.email).where(User.name == "Mia"))
        answer = client.post(page, data={"csrf_token": form_token(client, page), "email": address})
        answers.append((answer.status_code, answer.headers.get("location")))
    assert len(set(answers)) == 1 and answers[0][0] == 303  # the same answer for all three
    assert len(smtp.RECEIVED) == 2
    local, directory = smtp.RECEIVED
    assert "/password/set?token=" in text_of(local["data"])
    assert "/password/set" not in text_of(directory["data"]) and "LDAP" in text_of(directory["data"])
    with client.app.state.database.session() as db:
        assert len(db.scalars(select(AuditEvent).where(AuditEvent.action == "password.reset_requested")).all()) == 2


def test_setting_the_password_from_the_link_ends_the_sessions_and_signs_nobody_in(site):
    client, people = site
    page = "/password/forgot"
    with client.app.state.database.session() as db:
        address = db.get(User, people["mia"].id).email
    client.post(page, data={"csrf_token": form_token(client, page), "email": address})
    link = link_in(smtp.RECEIVED[-1]["data"])
    path = link[len(ORIGIN):]
    shown = client.get(path)
    assert shown.status_code == 200 and shown.headers.get("referrer-policy") == "no-referrer"
    token = path.split("token=")[1]
    refused = client.post("/password/set", data={"csrf_token": form_token(client, path), "token": token,
                                                 "password": NEW_PASSWORD, "again": "something-else-1"})
    assert refused.status_code == 422
    done = client.post("/password/set", data={"csrf_token": form_token(client, path), "token": token,
                                              "password": NEW_PASSWORD, "again": NEW_PASSWORD})
    assert done.status_code == 303 and done.headers["location"].startswith("/login")
    assert "flowyard_session" not in done.cookies
    again = client.get(path)
    assert again.status_code == 410 and "/password/forgot" in again.text
    with client.app.state.database.session() as db:
        assert accounts.verify_password(NEW_PASSWORD, db.get(User, people["mia"].id).password_hash)
        assert db.scalars(select(AuditEvent.action).where(AuditEvent.action == "password.set_from_link")).all()


def test_asking_too_often_sends_no_more(site):
    client, people = site
    page = "/password/forgot"
    with client.app.state.database.session() as db:
        address = db.get(User, people["mia"].id).email
    for _ in range(6):
        client.post(page, data={"csrf_token": form_token(client, page), "email": address})
    assert len(smtp.RECEIVED) == password_links.PER_ADDRESS


def test_an_admin_invites_without_a_password_and_sends_it_again(site):
    client, people = site
    sign_in(client, people["admin"])
    page = "/settings?section=users"
    answer = client.post("/settings/users", data={"csrf_token": form_token(client, page), "name": "Ivy",
                                                   "email": "ivy@example.com", "role": "member", "password": ""})
    assert answer.status_code == 303 and "saved=user_invited" in answer.headers["location"]
    with client.app.state.database.session() as db:
        ivy = db.scalar(select(User).where(User.email == "ivy@example.com"))
        assert ivy.password_hash is None
    first = link_in(smtp.RECEIVED[-1]["data"])
    again = client.post(f"/settings/users/{ivy.id}/invite", data={"csrf_token": form_token(client, page)})
    assert again.status_code == 303 and "saved=user_invited" in again.headers["location"]
    second = link_in(smtp.RECEIVED[-1]["data"])
    assert first != second
    with client.app.state.database.session() as db:
        assert password_links.find(db, first.split("token=")[1]) is None
        assert db.scalars(select(AuditEvent.action).where(AuditEvent.action == "user.invited")).all() == \
            ["user.invited", "user.invited"]


def test_without_a_mail_server_a_password_is_needed_and_nothing_is_offered(site):
    client, people = site
    with client.app.state.database.session() as db:
        mail.turn_off(db, db.get(User, people["admin"].id), ip=None)
    assert "/password/forgot" not in client.get("/login").text
    assert client.get("/password/forgot").status_code == 404
    sign_in(client, people["admin"])
    page = "/settings?section=users"
    refused = client.post("/settings/users", data={"csrf_token": form_token(client, page), "name": "Ivy",
                                                   "email": "ivy@example.com", "role": "member", "password": ""})
    assert refused.status_code == 422


def test_the_sign_in_page_offers_the_forgotten_password(site):
    client, _people = site
    assert 'href="/password/forgot"' in client.get("/login").text


def test_the_mail_of_a_forgotten_password_goes_after_its_commit_and_holds_no_session(site, monkeypatch):
    """Review of 3. 12., 2, and the audit of 24. 12.: a write waits for no mail server, and a dozen letters to a silent
    one held every connection of the pool."""
    client, people = site
    database, seen, real = client.app.state.database, [], mail.send_prepared

    def send(*given, **more):
        out = database.engine.pool.checkedout()
        with database.session() as other:  # what another connection sees at that moment
            seen.append((out, len(other.scalars(select(PasswordLink)).all())))
        return real(*given, **more)

    monkeypatch.setattr(mail, "send_prepared", send)
    with database.session() as db:
        address, page = db.get(User, people["mia"].id).email, "/password/forgot"
    for _ in range(2):
        client.post(page, data={"csrf_token": form_token(client, page), "email": address})
    assert seen == [(0, 1), (0, 2)] and len(smtp.RECEIVED) == 2  # asking again cancels nothing (audit of 5. 12., M3)


def test_an_invitation_not_sent_leaves_the_account_to_send_it_again(site, monkeypatch):
    """Review of 3. 12., 2: the account and its link are committed before the mail; a mail that fails says so."""
    client, people = site

    def failing(*args, **kwargs):
        raise mail.MailFailed("SMTPServerDisconnected: gone")

    monkeypatch.setattr(mail, "deliver", failing)
    sign_in(client, people["admin"])
    page = "/settings?section=users"
    answer = client.post("/settings/users", data={"csrf_token": form_token(client, page), "name": "Ivy",
                                                   "email": "ivy@example.com", "role": "member", "password": ""})
    assert answer.status_code == 422 and "SMTPServerDisconnected" in answer.text
    with client.app.state.database.session() as db:
        assert db.scalar(select(User).where(User.email == "ivy@example.com")) is not None


def test_an_invitation_of_a_server_turned_off_meanwhile_says_so_in_the_reader_s_language(site, monkeypatch):
    def off(*args, **kwargs):
        raise mail.NotConfigured()

    monkeypatch.setattr(mail, "deliver", off)
    client, people = site
    with client.app.state.database.session() as db:
        db.get(User, people["admin"].id).language = "cs"
    sign_in(client, people["admin"])
    answer = client.post("/settings/users", data={"csrf_token": form_token(client, "/settings?section=users"), "name": "Ivy",
                                                   "email": "ivy@example.com", "role": "member", "password": ""})
    assert answer.status_code == 422 and "no mail server" not in answer.text and "poštovní server je vypnutý" in answer.text


def test_a_password_set_otherwise_or_a_disabled_account_ends_its_links(site):
    """Review of 3. 12., 3: an admin's new password, one's own change and disabling end the links."""
    from flowyard import users_admin

    client, people = site
    with client.app.state.database.session() as db:
        mia = db.get(User, people["mia"].id)
        token = password_links.make(db, mia, "reset", actor=None)
        users_admin.set_password(db, db.get(User, people["admin"].id), mia.id, "set-by-the-admin-1")
        assert password_links.find(db, token) is None
        token = password_links.make(db, mia, "reset", actor=None)
        users_admin.disable(db, db.get(User, people["admin"].id), mia.id)
        assert db.scalars(select(PasswordLink).where(PasswordLink.user_id == mia.id)).all() == []


def test_a_link_is_used_once_even_twice_at_once(site, monkeypatch):
    """Review of 3. 12., 4: the second of two uses of one link (its check passed before the first deleted it) is
    refused."""
    client, people = site
    with client.app.state.database.session() as db:
        token = password_links.make(db, db.get(User, people["mia"].id), "reset", actor=None)
    real_find = password_links.find
    with client.app.state.database.session() as db:
        held = real_find(db, token)
    monkeypatch.setattr(password_links, "find", lambda db, token: db.get(PasswordLink, held.id) or held)
    with client.app.state.database.session() as db:
        assert password_links.use(db, token, NEW_PASSWORD, NEW_PASSWORD, ip=None) is not None
    with client.app.state.database.session() as db:
        assert password_links.use(db, token, "another-password-1", "another-password-1", ip=None) is None
