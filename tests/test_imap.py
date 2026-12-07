# SPDX-License-Identifier: AGPL-3.0-or-later
"""The credential of a mailbox and its connection (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23,
Task 1): to the checked address, TLS from the start, STARTTLS or none, the host's name checked."""
from __future__ import annotations

import ssl

import pytest
from cryptography.fernet import Fernet

from flowyard import projects
from flowyard.credentials import service, store
from flowyard.engine import StepFailed
from flowyard.nodes.services import imapconnect
from flowyard.secret_box import SecretBox
from tests._world import build
from tests.fakes import imap, tls

BOX = SecretBox([Fernet.generate_key().decode()])


def test_a_mailbox_credential_takes_its_fields(database):
    people, ids = build(database)
    with database.session() as db:
        made = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Inbox", type="imap",
                              production={"host": "imap.example.com", "user": "ada", "password": "pa55"})
        assert store.get(BOX, made, "production") == {"host": "imap.example.com", "port": "", "security": "tls",
                                                      "user": "ada", "password": "pa55"}
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Bad", type="imap",
                       production={"host": "imap.example.com:993", "security": "loud", "user": "ada"})
    assert {(problem.field, problem.message) for problem in refused.value.problems} == {
        ("production.host", "A host is a name such as db.example.com or an address such as 10.0.0.5."),
        ("production.security", "This value does not fit here."), ("production.password", "Fill this in.")}


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    cert, key = tls.certificate(tmp_path_factory.mktemp("imap"), "mail.test")
    return cert, tls.server_context(cert, key)


def values(port, **more):
    return {"host": "127.0.0.1", "port": str(port), "security": "none", "user": imap.USER, "password": imap.PASSWORD,
            **more}


def test_it_signs_in_and_says_why_it_cannot(certificate):
    box = imap.Mailbox()
    server, port = imap.start(box)
    try:
        client = imapconnect.connect(values(port), ["127.0.0.1"], 10)
        assert client.select("INBOX")[0] == "OK"
        client.logout()
        assert "LOGIN" in box.log and imap.PASSWORD not in " ".join(box.log)
        with pytest.raises(StepFailed) as failed:
            imapconnect.connect(values(port, password="s3cr3t-guess"), ["127.0.0.1"], 10)
        assert failed.value.message == "The service answered with an error: {detail}"
        assert "s3cr3t-guess" not in str(failed.value.values)
        with pytest.raises(StepFailed) as refused:
            imapconnect.connect(values(port), [], 10)
        assert refused.value.message == "The connection was refused: {detail}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_tls_checks_the_name_of_the_host(security, certificate, monkeypatch):
    from flowyard.net import guard

    cert, context = certificate
    box = imap.Mailbox()
    server, port = imap.start(box, tls=context, from_start=security == "tls")
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *args, **kwargs: real(cafile=str(cert)))
    monkeypatch.setattr(guard, "system_resolver", lambda host, port: ["127.0.0.1"])  # mail.test is 127.0.0.1
    try:
        client = imapconnect.connect(values(port, host="mail.test", security=security), ["mail.test", "127.0.0.1"], 10)
        assert client.select("INBOX")[0] == "OK"
        client.logout()
        assert security == "tls" or box.log.index("STARTTLS") < box.log.index("LOGIN")
        with pytest.raises(StepFailed) as failed:
            imapconnect.connect(values(port, security=security), ["127.0.0.1"], 10)  # 127.0.0.1 is not its name
        assert "SSLCertVerificationError" in failed.value.values["detail"]
    finally:
        server.shutdown()
        server.server_close()


def test_a_password_beyond_ascii_signs_in_through_authenticate_plain():
    """Review of plan 23, I2: LOGIN takes ASCII only; AUTHENTICATE PLAIN takes UTF-8; no way at all is said."""
    box = imap.Mailbox(password="heslo-ř")
    server, port = imap.start(box)
    try:
        client = imapconnect.connect(values(port, password="heslo-ř"), ["127.0.0.1"], 10)
        assert "AUTHENTICATE" in box.log and "LOGIN" not in box.log
        assert "MOVE" in client.capabilities  # read again after sign-in (I1): servers name it only then
        client.logout()
        box.auth_plain = False
        with pytest.raises(StepFailed) as failed:
            imapconnect.connect(values(port, password="heslo-ř"), ["127.0.0.1"], 10)
        assert failed.value.message == "The server takes only a user and password in ASCII."
    finally:
        server.shutdown()
        server.server_close()
