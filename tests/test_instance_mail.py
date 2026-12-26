# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Email (the owner, 3. 12.): the instance's own mail server, for invitations, a forgotten password and
notifications. The admins of the instance set it; its password is kept encrypted and never shown; a test email says
how the server answered, without the password."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from flowyard import mail
from flowyard.models import AuditEvent, Setting
from flowyard.projects import Invalid
from flowyard.roles import Forbidden
from flowyard.secret_box import SecretBox
from tests._world import add_user
from tests.fakes import smtp

BOX = SecretBox(Fernet.generate_key().decode())
PASSWORD = "s3cret-mail-pass"


@pytest.fixture
def people(database):
    with database.session() as db:
        return {"admin": add_user(db, "Admin", "admin"), "mia": add_user(db, "Mia", "member")}


@pytest.fixture
def server():
    smtp.RECEIVED.clear()
    found, port = smtp.start()
    yield port
    found.shutdown()
    found.server_close()


def save(database, actor, **changes):
    with database.session() as db:
        return mail.save(db, actor, changes, box=BOX, ip=None)


def test_nothing_is_set_until_an_admin_sets_it(database, people):
    with database.session() as db:
        assert mail.config(db) is None
    with pytest.raises(Forbidden):
        save(database, people["mia"], host="mail.example.com", sender="flowyard@example.com")


def test_the_values_are_kept_the_password_encrypted_and_never_given_back(database, people):
    found = save(database, people["admin"], host="Mail.Example.com", port="587", security="starttls", user="robot",
                 password=PASSWORD, sender='"Flowyard" <flowyard@example.com>')
    assert (found.host, found.port, found.security, found.user, found.sender, found.password_set) == \
        ("mail.example.com", 587, "starttls", "robot", '"Flowyard" <flowyard@example.com>', True)
    with database.session() as db:
        stored = db.scalar(select(Setting).where(Setting.key == mail.PASSWORD_KEY))
        assert stored.is_secret and PASSWORD not in stored.value
        details = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "settings.email_saved")).all()
        assert details and PASSWORD not in str(details)
    kept = save(database, people["admin"], host="mail.example.com", port="587", security="starttls", user="robot",
                password="", sender="flowyard@example.com")  # an empty password keeps the stored one
    assert (kept.sender, kept.password_set) == ("flowyard@example.com", True)
    # another security or port is another way to the server: the password is asked again (security audit of 12. 12.)
    with pytest.raises(Invalid):
        save(database, people["admin"], host="mail.example.com", port="", security="tls", user="robot", password="",
             sender="flowyard@example.com")
    kept = save(database, people["admin"], host="mail.example.com", port="", security="tls", user="robot",
                password=PASSWORD, sender="flowyard@example.com")
    assert (kept.port, kept.security, kept.password_set) == (None, "tls", True)
    forgotten = save(database, people["admin"], host="mail.example.com", security="tls", user="robot", password="",
                     forget_password="1", sender="flowyard@example.com")
    assert forgotten.password_set is False


@pytest.mark.parametrize(("changes", "field"), [
    ({"host": "", "sender": "a@example.com", "user": "x"}, "host"),
    ({"host": "mail example", "sender": "a@example.com"}, "host"),
    ({"host": "mail.example.com", "sender": "a@example.com", "port": "70000"}, "port"),
    ({"host": "mail.example.com", "sender": "a@example.com", "security": "ssl3"}, "security"),
    ({"host": "mail.example.com", "sender": ""}, "sender"),
    ({"host": "mail.example.com", "sender": "nobody"}, "sender"),
    ({"host": "mail.example.com", "sender": "a@example.com\r\nBcc: x@example.com"}, "sender"),
])
def test_wrong_values_are_refused_at_their_field(database, people, changes, field):
    with pytest.raises(Invalid) as refused:
        save(database, people["admin"], **changes)
    assert [problem.field for problem in refused.value.problems] == [field]


def test_a_password_kept_does_not_go_to_another_server_unasked(database, people):
    """As LDAP's bind password: changing the server or the user asks for the password again."""
    save(database, people["admin"], host="mail.example.com", user="robot", password=PASSWORD,
         sender="flowyard@example.com")
    with pytest.raises(Invalid) as refused:
        save(database, people["admin"], host="mail.attacker.example", user="robot", password="",
             sender="flowyard@example.com")
    assert [problem.field for problem in refused.value.problems] == ["password"]


def test_turned_off_it_forgets_everything(database, people):
    save(database, people["admin"], host="mail.example.com", user="robot", password=PASSWORD,
         sender="flowyard@example.com")
    with database.session() as db:
        mail.turn_off(db, people["admin"], ip=None)
    with database.session() as db:
        assert mail.config(db) is None
        assert db.scalar(select(Setting).where(Setting.key.like("mail.%"))) is None


def test_a_test_email_goes_through_the_server(database, people, server):
    save(database, people["admin"], host="127.0.0.1", port=str(server), security="none", user="robot",
         password=PASSWORD, sender='"Flowyard" <flowyard@example.com>')
    with database.session() as db:
        mail.deliver(db, mail.test_letter(db, people["admin"], "admin@example.com", ip=None), box=BOX)
    assert len(smtp.RECEIVED) == 1
    got = smtp.RECEIVED[0]
    assert got["to"] == ["admin@example.com"] and "Subject: Flowyard: a test email" in got["data"]
    assert got["auth"] == [b"robot", PASSWORD.encode()]
    with database.session() as db:
        assert db.scalars(select(AuditEvent.details).where(AuditEvent.action == "settings.email_tested")).all() == \
            [{"to": "admin@example.com"}]


def test_a_failed_test_says_the_server_s_words_never_the_password(database, people, server):
    save(database, people["admin"], host="127.0.0.1", port=str(server), security="none", user="robot",
         password=PASSWORD, sender="flowyard@example.com")
    with database.session() as db, pytest.raises(mail.MailFailed) as failed:
        mail.deliver(db, mail.test_letter(db, people["admin"], "nobody@refused.example.com", ip=None), box=BOX)
    assert failed.value.detail and PASSWORD not in failed.value.detail
    with database.session() as db, pytest.raises(Invalid):
        mail.test_letter(db, people["admin"], "not an address", ip=None)


def test_without_a_server_nothing_is_sent(database, people):
    with database.session() as db, pytest.raises(mail.NotConfigured):
        mail.deliver(db, mail.Letter("a@example.com", "Subject", "Text"), box=BOX)


def test_the_settings_page_has_the_section_and_never_the_password(client, people):
    from tests._world import sign_in
    from tests.conftest import form_token

    sign_in(client, people["admin"])
    page = client.get("/settings?section=email")
    assert page.status_code == 200 and 'action="/settings/email"' in page.text
    answer = client.post("/settings/email", data={
        "csrf_token": form_token(client, "/settings?section=email"), "host": "mail.example.com", "port": "",
        "security": "starttls", "user": "robot", "password": PASSWORD, "sender": "flowyard@example.com"})
    assert answer.status_code == 303 and "saved=email_saved" in answer.headers["location"]
    shown = client.get("/settings?section=email").text
    assert PASSWORD not in shown and 'value="mail.example.com"' in shown and 'action="/settings/email/test"' in shown
    sign_in(client, people["mia"])
    assert client.get("/settings?section=email").status_code in (403, 404)
