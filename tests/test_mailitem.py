# SPDX-License-Identifier: AGPL-3.0-or-later
"""A mail as an item (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 2): its fields, its
bodies, its attachments as files of the run within their caps, and mails that try to break it."""
from __future__ import annotations

from email.message import EmailMessage

from flowyard.files import FileTooLarge, RunFilesFull
from flowyard.nodes.services import mailitem
from tests._engine import MemoryFiles


def _mail() -> bytes:
    message = EmailMessage()
    message["From"] = '"Ada Lovelace" <ada@example.com>'
    message["To"] = "bob@example.com, Eve <eve@example.com>"
    message["Cc"] = "cc@example.com"
    message["Reply-To"] = "orders@example.com"
    message["Subject"] = "=?utf-8?q?P=C5=99=C3=ADloha_k_objedn=C3=A1vce?="
    message["Date"] = "Sat, 29 Nov 2026 08:15:00 +0100"
    message["Message-ID"] = "<order-7@example.com>"
    message.set_content("Hello Bob,\nthe order is attached.")
    message.add_alternative("<p>Hello <b>Bob</b></p><script>alert(1)</script>", subtype="html")
    message.add_attachment(b"id,total\n7,120\n", maintype="text", subtype="csv", filename="../../etc/order.csv")
    inner = EmailMessage()
    inner["Subject"] = "Forwarded"
    inner.set_content("inside")
    message.add_attachment(inner)
    return message.as_bytes()


def test_a_mail_gives_its_fields_bodies_and_attachments():
    fields, attachments = mailitem.read(_mail())
    assert fields["from"] == {"name": "Ada Lovelace", "address": "ada@example.com"}
    assert fields["to"] == [{"name": "", "address": "bob@example.com"}, {"name": "Eve", "address": "eve@example.com"}]
    assert fields["cc"] == [{"name": "", "address": "cc@example.com"}]
    assert fields["reply_to"] == [{"name": "", "address": "orders@example.com"}]
    assert fields["subject"] == "Příloha k objednávce" and fields["message_id"] == "<order-7@example.com>"
    assert fields["date"] == "2026-11-29T08:15:00+01:00"
    assert fields["text"].startswith("Hello Bob,\nthe order is attached.")
    assert fields["html"].startswith("<p>Hello <b>Bob</b></p><script>")  # data, never shown as a page
    assert [(one.name, one.mime) for one in attachments] == [("order.csv", "text/csv"), ("message.eml", "message/rfc822")]
    files = MemoryFiles()
    item = mailitem.item(fields, attachments, files.save)
    assert [one["name"] for one in item["json"]["attachments"]] == ["order.csv", "message.eml"]
    assert item["json"]["attachments"][0] == {"name": "order.csv", "mime": "text/csv", "size": 15, "file": "attachment_1"}
    assert files.files[item["binary"]["attachment_1"]["id"]] == b"id,total\n7,120\n"
    assert b"Subject: Forwarded" in files.files[item["binary"]["attachment_2"]["id"]]
    assert "attachments_left_out" not in item["json"]


def test_attachments_past_the_caps_are_named_and_left_out():
    fields, attachments = mailitem.read(_mail())
    calls = []

    def save(stream, name, mime):
        calls.append(name)
        if name == "order.csv":
            raise FileTooLarge(10)
        raise RunFilesFull()

    item = mailitem.item(fields, attachments, save)
    assert item["json"]["attachments_left_out"] == ["order.csv", "message.eml"] and item.get("binary", {}) == {}
    assert mailitem.item(fields, attachments, save, with_files=False)["json"]["attachments"] == [
        {"name": "order.csv", "mime": "text/csv", "size": 15}, {"name": "message.eml", "mime": "message/rfc822",
                                                                "size": item["json"]["attachments"][1]["size"]}]


def test_long_bodies_are_cut_and_a_hostile_mail_does_not_break_it():
    long = EmailMessage()
    long["Subject"] = "Long"
    long.set_content("x" * (mailitem.MAX_BODY + 50))
    fields, _ = mailitem.read(long.as_bytes())
    assert len(fields["text"]) == mailitem.MAX_BODY and fields["cut"] == ["text"]
    hostile = (b"From: =?unknown-8bit?q?=FF=FE?= <\xff\xfe@example.com>\r\n"
               b"To: undisclosed-recipients:;\r\n"
               b"Subject: =?utf-8?b?not base64!?= \xc3\x28 ok\r\n"
               b"Date: yesterday\r\n"
               b"Content-Type: text/plain; charset=x-no-such-charset\r\n\r\n"
               b"caf\xe9\r\n")
    fields, attachments = mailitem.read(hostile)
    assert fields["date"] == "" and fields["to"] == [] and attachments == []
    assert "ok" in fields["subject"] and "\r" not in fields["subject"] and "\n" not in fields["subject"]
    assert fields["text"].startswith("caf")
    fields, attachments = mailitem.read(b"")
    assert fields["subject"] == "" and fields["from"] == {"name": "", "address": ""} and attachments == []


def test_a_mail_too_deep_to_parse_still_gives_its_headers():
    """Review of plan 23, C1: a mail that breaks the parser (1000 nested parts) must not stop the mailbox."""
    head = b"From: shop@example.com\r\nSubject: Deep\r\nMIME-Version: 1.0\r\n"
    body = b"".join(b'Content-Type: multipart/mixed; boundary="b%d"\r\n\r\n--b%d\r\n' % (n, n) for n in range(1000))
    fields, attachments = mailitem.read(head + body)
    assert fields["unreadable"] is True and fields["subject"] == "Deep" and attachments == []
    assert fields["from"] == {"name": "", "address": "shop@example.com"}


def test_raw_utf8_names_a_nul_in_a_type_and_long_headers_are_tamed():
    """Review of plan 23, C3 and M6: names written as raw UTF-8 (RFC 6532), a NUL in a part's type, headers
    capped."""
    raw = ("From: Jiří Novák <jiri@example.com>\r\nTo: " + ", ".join(f"p{n}@example.com" for n in range(150))
           + "\r\nSubject: " + "x" * 5000 + "\r\nMIME-Version: 1.0\r\n"
           'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\nContent-Type: text/plain\r\n\r\nhi\r\n'
           "--b\r\nContent-Type: application/pd\x00f\r\nContent-Disposition: attachment; filename=a.pdf\r\n\r\nPDF\r\n"
           "--b--\r\n").encode("utf-8")
    fields, attachments = mailitem.read(raw)
    assert fields["from"] == {"name": "Jiří Novák", "address": "jiri@example.com"}
    assert len(fields["to"]) == 100 and len(fields["subject"]) == 1000
    assert [(one.name, one.mime) for one in attachments] == [("a.pdf", "application/pdf")]  # the NUL gone
    import json

    json.dumps(fields).encode("utf-8")  # no lone surrogate left: a run can count and keep it
    fields, attachments = mailitem.read(raw.replace(b"application/pd\x00f", b"bad type; x=1"))
    assert [one.mime for one in attachments] == ["text/plain"]  # what is no type: the parser's own default
