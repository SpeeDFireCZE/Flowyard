# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send email (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 2)."""
from __future__ import annotations

import io

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from tests._engine import MemoryFiles, context, definition, edge, node
from tests.fakes import smtp


@pytest.fixture(scope="module")
def server():
    running, port = smtp.start()
    yield port
    running.shutdown()
    running.server_close()


def send(port, params, items=None, allowed=("127.0.0.1",), files=None, host="127.0.0.1", security="none", sender="ada@example.com"):
    smtp.RECEIVED.clear()
    values = Values({"host": host, "port": str(port), "security": security, "user": "ada", "password": "pa55",
                     "from": sender}, [host], "smtp", "Mail")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("e", "sendEmail", "Mail", params, 200), credentials={"smtp": 4})], [edge("m", "e")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items or [{"json": {"who": "Bob"}}],
                       context=context(allowed_hosts=list(allowed), credential=lambda _id: values, files=files or MemoryFiles()),
                       on_step=records.append)
    return outcome, records[-1]


def test_an_email_for_each_item_with_its_text_and_html(server):
    outcome, record = send(server, {"to": "bob@example.com, eve@example.com", "cc": "cc@example.com",
                                    "bcc": "hidden@example.com", "subject": "Hi {{ json.who }}",
                                    "text": "Hello {{ json.who }}", "html": "<p>Hello</p>"},
                           items=[{"json": {"who": "Bob"}}, {"json": {"who": "Eve"}}])
    assert outcome.status == "success" and len(smtp.RECEIVED) == 2
    first = smtp.RECEIVED[0]
    assert first["from"] == "ada@example.com" and first["auth"] == [b"ada", b"pa55"]
    assert sorted(first["to"]) == ["bob@example.com", "cc@example.com", "eve@example.com", "hidden@example.com"]
    assert "Subject: Hi Bob" in first["data"] and "hidden@example.com" not in first["data"]
    assert "Hello Bob" in first["data"] and "<p>Hello</p>" in first["data"]
    assert record.outputs["main"][0]["json"]["email"]["to"] == ["bob@example.com", "eve@example.com"]


def test_a_mail_goes_to_a_thousand_people(server):
    """Each recipient is an answer of the server; five hundred answers were taken for one that never ends, and nobody got
    the mail (review of the audit's changes)."""
    outcome, record = send(server, {"to": "bob@example.com", "bcc": ", ".join(f"c{number}@example.com" for number in range(1000)),
                                    "subject": "News", "text": "Hello"})
    assert outcome.status == "success", record.error
    assert len(smtp.RECEIVED[0]["to"]) == 1001


@pytest.mark.parametrize(("sender", "envelope", "header"), [
    ("Shop <info@example.com>", "info@example.com", "Shop <info@example.com>"), ("<info@example.com>", "info@example.com", "info@example.com"),
    ('"The \\"Shop\\"" <info@example.com>', "info@example.com", '"The \\"Shop\\"" <info@example.com>'),
    ("info@example.com <info@example.com>", "info@example.com", '"info@example.com" <info@example.com>'),  # as Outlook copies it
    ("Shop, Ltd. <info@example.com>", "info@example.com", '"Shop, Ltd." <info@example.com>'),
    ("Shop: IT (Prague) <info@example.com>", "info@example.com", '"Shop: IT (Prague)" <info@example.com>'),
    ("info@example.com, two@example.com", "info@example.com", "info@example.com"), ("info@example.com;", "info@example.com", "info@example.com"),
    ("root", "root", "root"), ("info@[192.168.1.5]", "info@[192.168.1.5]", "info@[192.168.1.5]"),
    ("a.b..c@example.com", "a.b..c@example.com", "a.b..c@example.com")])
def test_a_sender_that_was_good_enough_before_sends(server, sender, envelope, header):
    """Read as strictly as a recipient somebody types, every mail of such a credential failed (review of the audit's changes)."""
    outcome, record = send(server, {"to": "bob@example.com", "subject": "x", "text": "y"}, sender=sender)
    assert outcome.status == "success", record.error
    [mail] = smtp.RECEIVED
    assert mail["from"] == envelope and f"From: {header}\r\n" in mail["data"]


@pytest.mark.parametrize("sender", ["", "a b", "x@y@z", "Shop <>", "a@example.com\r\nBcc: b@example.com", "@example.com"])
def test_a_sender_that_is_none_says_so(server, sender):
    outcome, record = send(server, {"to": "bob@example.com", "subject": "x", "text": "y"}, sender=sender)
    assert outcome.status == "error" and record.error["message"] == "“{address}” is no email address." and smtp.RECEIVED == []


def test_files_of_the_item_go_along(server):
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"report body"), "report.txt", "text/plain")
    outcome, _record = send(server, {"to": "bob@example.com", "subject": "Report", "text": "See it.", "attachments": "data"},
                            items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=files)
    assert outcome.status == "success" and 'filename="report.txt"' in smtp.RECEIVED[0]["data"]


def test_an_internal_host_not_allowed_is_refused_and_a_bad_address_says_so(server):
    outcome, record = send(server, {"to": "bob@example.com", "subject": "x", "text": "y"}, allowed=())
    assert outcome.status == "error" and record.error["message"] == "This address may not be called: {refused_said}"
    assert smtp.RECEIVED == []
    outcome, record = send(server, {"to": "bob@example.com\nBcc: all@example.com", "subject": "x", "text": "y"})
    assert outcome.status == "error" and record.error["message"] == "“{address}” is no email address."


def test_names_in_addresses_one_line_subject_its_date_and_who_was_refused(server):
    """Review of plan 22: "Name <address>" and <address> taken (a comma inside quotes too); a subject keeps one
    line; a Date; a Message-ID of the sender's domain; recipients the server refused are said, not dropped."""
    outcome, record = send(server, {"to": '"Doe, Bob" <bob@example.com>, <eve@example.com>, x@refused.example.com',
                                    "subject": "Line one\nline two", "text": "y"})
    assert outcome.status == "success", record.error
    data = smtp.RECEIVED[0]["data"]
    assert smtp.RECEIVED[0]["to"] == ["bob@example.com", "eve@example.com"]
    assert '"Doe, Bob" <bob@example.com>' in data and "Subject: Line one line two" in data
    assert "\nDate: " in data and "@example.com>" in data.split("Message-ID:", 1)[1].split("\n", 1)[0]
    said = record.outputs["main"][0]["json"]["email"]
    assert said["refused"] == ["x@refused.example.com"] and said["to"][0] == '"Doe, Bob" <bob@example.com>'
    for bad in ("bob", "bob@", "a@b@c", "@example.com"):
        outcome, record = send(server, {"to": bad, "subject": "x", "text": "y"})
        assert record.error["message"] == "“{address}” is no email address.", bad


def test_a_file_of_the_item_that_is_gone_says_so(server):
    gone = {"id": "f9", "name": "x.txt", "mime": "text/plain", "size": 1, "sha256": "0" * 64}
    outcome, record = send(server, {"to": "bob@example.com", "text": "y", "attachments": "data"},
                           items=[{"json": {}, "binary": {"data": gone}}])
    assert record.error["message"] == "The file “{name}” of the item is gone."


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    from tests.fakes import tls

    cert, key = tls.certificate(tmp_path_factory.mktemp("tls"), "mail.test")
    return cert, tls.server_context(cert, key)


@pytest.mark.parametrize("security", ["starttls", "tls"])
def test_tls_checks_the_name_of_the_host_not_the_address_it_connected_to(security, certificate, monkeypatch):
    """The connection goes to the checked address, TLS checks the credential's host against the certificate."""
    import ssl

    from flowyard.net import guard

    cert, context = certificate
    running, port = smtp.start(tls=context, from_start=security == "tls")
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *args, **kwargs: real(cafile=str(cert)))  # its authority
    monkeypatch.setattr(guard, "system_resolver", lambda host, port: ["127.0.0.1"])  # mail.test is 127.0.0.1
    try:
        outcome, record = send(port, {"to": "bob@example.com", "text": "y"}, host="mail.test", security=security,
                               allowed=("mail.test", "127.0.0.1"))
        assert outcome.status == "success", record.error
        assert security == "tls" or smtp.RECEIVED[0]["tls"]
        outcome, record = send(port, {"to": "bob@example.com", "text": "y"}, security=security)  # 127.0.0.1: not its name
        assert outcome.status == "error" and "SSLCertVerificationError" in record.error["values"]["detail"]
    finally:
        running.shutdown()
        running.server_close()


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("to", "sent"), [
    ("bob@example.com, , eve@example.com,", ["bob@example.com", "eve@example.com"]),
    ("bob@example.com; eve@example.com", ["bob@example.com", "eve@example.com"]),
    ("{{ ['bob@example.com', 'eve@example.com'] }}", ["bob@example.com", "eve@example.com"]),
    ("{{ json.nobody or 'bob@example.com' }}", ["bob@example.com"]),
    ("bob@hráčky.example", ["bob@xn--hrky-6na8x.example"]),
    ('"Doe; Bob, Jr." <bob@example.com>', ["bob@example.com"])])
def test_addresses_as_people_and_items_give_them(server, to, sent):
    """A comma too many, a list of an item or a domain with accents failed the mail."""
    outcome, record = send(server, {"to": to, "subject": "x", "text": "y"})
    assert outcome.status == "success", record.error
    assert smtp.RECEIVED[0]["to"] == sent


def test_a_mail_to_hidden_people_only_has_no_empty_to(server):
    outcome, _record = send(server, {"to": "", "bcc": "bob@example.com", "subject": "x", "text": "y"})
    assert outcome.status == "success" and "\nTo:" not in smtp.RECEIVED[0]["data"]
    outcome, record = send(server, {"to": " , ", "subject": "x", "text": "y"})
    assert outcome.status == "error" and record.error["message"] == "The email has nobody to go to."


@pytest.mark.parametrize("mime", ["message/rfc822", "multipart/mixed", "", "text", "application/pdf"])
def test_any_kind_of_file_arrives_as_it_was(server, mime):
    """A mail attached to a mail went in base64, which its kind does not allow: it arrived empty."""
    import email

    content = b"Subject: inside\r\nContent-Type: text/plain\r\n\r\nHello \xff"
    files = MemoryFiles()
    ref = files.save(io.BytesIO(content), "mail.eml", mime)
    outcome, record = send(server, {"to": "bob@example.com", "text": "See it.", "attachments": "data"},
                           items=[{"json": {}, "binary": {"data": ref.to_json()}}], files=files)
    assert outcome.status == "success", record.error
    [attached] = [part for part in email.message_from_string(smtp.RECEIVED[0]["data"]).walk() if part.get_filename()]
    assert attached.get_filename() == "mail.eml" and attached.get_payload(decode=True) == content
