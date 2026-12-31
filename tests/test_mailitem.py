# SPDX-License-Identifier: AGPL-3.0-or-later
"""A mail as an item (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 2): its fields, its
bodies, its attachments as files of the run within their caps, and mails that try to break it."""
from __future__ import annotations

import base64
import time
from email.message import EmailMessage

import pytest

from flowyard.files import FileTooLarge, RunFilesFull
from flowyard.nodes.services import mailitem
from tests._engine import MemoryFiles
from tests._speed import slower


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


def test_the_text_of_a_mail_is_its_words_alone():
    """Every mail ends with the end of a line: no Only when, IF or Switch met one (plan 95)."""
    message = EmailMessage()
    message.set_content("\nAno\n\n")
    message.add_alternative("<p>Ano</p>\n", subtype="html")
    fields, _files = mailitem.read(message.as_bytes())
    assert (fields["text"], fields["html"]) == ("Ano", "<p>Ano</p>")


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


# Audit of 24. 12. 2026: what a mail costs is up to its sender. One look has a time and a size of its own for the network
# only; the reading of the mail and its files had no bound.
def _timed(raw):
    import time

    started = time.perf_counter()
    fields, attachments = mailitem.read(raw)
    return time.perf_counter() - started, fields, attachments


def _nested(depth, lines, line=b"\n"):
    """`depth` parts one in another, and `lines` lines in the innermost."""
    head = b"From: a@example.com\r\nTo: b@example.com\r\nSubject: Deep\r\nMIME-Version: 1.0\r\n"
    parts = [b'Content-Type: multipart/mixed; boundary="b%d"\r\n\r\n--b%d\r\n' % (one, one) for one in range(depth)]
    return head + b"".join(parts) + b"Content-Type: text/plain\r\n\r\n" + line * lines


@pytest.mark.parametrize("raw", [
    _nested(800, 200_000), _nested(60, 10), _nested(25, 400_000), _nested(0, 2_000_000),
    _nested(1, 0).replace(b"text/plain\r\n\r\n", b"text/plain\r\n") + b"a:\n" * 1_400_000], ids=[
    "eight hundred parts", "sixty", "many lines in many", "many lines", "headers without a value"])
def test_a_mail_that_takes_the_parser_long_gives_its_headers_only(raw):
    """Each line is held against the boundary of every part it is in: one mail of 25 MB kept its mailbox, and one of the
    four places all mailboxes have, at work for twenty minutes."""
    began = time.thread_time()
    fields, files = mailitem.read(raw)
    assert time.thread_time() - began < 3 * slower() and files == []
    assert fields["unreadable"] and fields["subject"] == "Deep" and fields["from"]["address"] == "a@example.com"


def test_an_ordinary_mail_of_parts_in_parts_is_read():
    fields, _files = mailitem.read(_nested(12, 2000, b"A line of a letter as people write it.\r\n"))
    assert "unreadable" not in fields and fields["text"].count("as people write it") == 2000


def test_a_long_header_is_cut_before_it_is_read():
    """1 MB of a subject took 12 s, by the square of its length."""
    head = b"From: a@example.com\r\nTo: " + b"b@example.com,\r\n " * 20_000 + b"c@example.com\r\nSubject: " + b"word " * 100_000
    took, fields, _ = _timed(head + b"\r\n\r\nThe text")
    assert took < 2.0 * slower() and fields["text"] == "The text" and fields["from"]["address"] == "a@example.com"
    assert fields["subject"].startswith("word word") and len(fields["to"]) == mailitem.MAX_ADDRESSES
    part = b"--b\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=" + b"a" * 900_000 + b"\r\n\r\nx\r\n"
    took, _, attachments = _timed(b"From: a@example.com\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n" + part + b"--b--\r\n")
    assert took < 2.0 * slower() and [one.data for one in attachments] == [b"x"]


def test_a_mail_of_thousands_of_parts_gives_its_headers_only():
    """A mail of 2 MB in 285 714 empty parts took 19 s and as many files."""
    took, fields, attachments = _timed(b"From: a@example.com\r\nSubject: Hi\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
                                       + b"--b\r\n\r\n" * 200_000 + b"--b--\r\n")
    assert took < 2.0 * slower() and attachments == [] and (fields["subject"], fields["unreadable"]) == ("Hi", True)
    long = b"From: a@example.com\r\nSubject: Hi\r\n" + b"To: " + b"b@example.com, " * 1000 + b"\r\n"
    took, fields, _ = _timed(b"From: a@example.com\r\nSubject: Hi\r\nContent-Type: message/rfc822\r\n\r\n" + long * 200)
    assert took < 2.0 * slower() and fields["unreadable"] is True  # an attached mail of thousands of long headers


def test_only_so_many_attachments_become_files():
    message = EmailMessage()
    message["From"] = "a@example.com"
    message.set_content("Many")
    for number in range(mailitem.MAX_FILES + 5):
        message.add_attachment(b"x", maintype="text", subtype="csv", filename=f"{number}.csv")
    files = MemoryFiles()
    item = mailitem.item(*mailitem.read(message.as_bytes()), files.save)
    assert len(files.files) == len(item["binary"]) == mailitem.MAX_FILES
    assert item["json"]["attachments_left_out"] == [f"{mailitem.MAX_FILES + number}.csv" for number in range(5)]
    assert len(item["json"]["attachments"]) == mailitem.MAX_FILES + 5


# --- mails as ordinary programs make them (audit of 24. 12. 2026: the files of most of these were lost without a word) ---

_HEAD = "From: Ada <ada@example.com>\r\nTo: bot@example.com\r\nSubject: Invoice\r\nMIME-Version: 1.0\r\n"
_INVOICE = b"%PDF-1.7 the invoice"


def _part(kind: str, body: str, more: str = "") -> str:
    return f"Content-Type: {kind}\r\n{more}\r\n{body}\r\n"


def _multi(kind: str, *parts: str, more: str = "") -> str:
    mark = f"b{len(parts)}x{sum(map(len, parts))}{kind[:3]}"
    return f'Content-Type: multipart/{kind}; boundary="{mark}"{more}\r\n\r\n' + "".join(
        f"--{mark}\r\n{one}" for one in parts) + f"--{mark}--\r\n"


_PDF = _part('application/pdf; name="invoice.pdf"', base64.b64encode(_INVOICE).decode(),
             'Content-Transfer-Encoding: base64\r\nContent-Disposition: attachment; filename="invoice.pdf"\r\n')
_TEXT, _HTML = _part("text/plain; charset=utf-8", "See the invoice."), _part("text/html; charset=utf-8", "<p>See it.</p>")
_SIGNATURE = _part('application/pkcs7-signature; name="smime.p7s"', "MIIB", "Content-Transfer-Encoding: base64\r\n")


@pytest.mark.parametrize(("body", "names", "text", "html"), [
    (_multi("mixed", _multi("alternative", _TEXT, _HTML), _PDF), ["invoice.pdf"], True, True),  # Gmail, Outlook
    (_multi("alternative", _TEXT, _multi("mixed", _HTML, _PDF, _part("text/html", "<br>"))),  # Apple Mail
     ["invoice.pdf", "attachment"], True, True),
    (_multi("signed", _multi("mixed", _TEXT, _PDF), _SIGNATURE), ["invoice.pdf", "smime.p7s"], True, False),
    (_multi("mixed", _multi("mixed", _TEXT, _PDF), _part("text/plain", "-- the list")),  # a list's footer
     ["invoice.pdf", "attachment"], True, False),
    (_PDF, ["invoice.pdf"], False, False),  # a scanner: the mail is the file
    (_multi("related", _HTML, _PDF), ["invoice.pdf"], False, True)])
def test_a_file_of_a_mail_is_kept_wherever_it_stands(body, names, text, html):
    fields, attachments = mailitem.read((_HEAD + body).encode())
    assert [one.name for one in attachments] == names
    assert next(one for one in attachments if one.name == "invoice.pdf").data == _INVOICE
    assert ("See the invoice." in fields["text"], "See it." in fields["html"]) == (text, html)


_LOGO = _part('image/png; name="logo.png"', "iVBO", 'Content-Transfer-Encoding: base64\r\nContent-ID: <logo>\r\n'
              'Content-Disposition: inline; filename="logo.png"\r\n')
_CALENDAR = _part('text/calendar; name="invite.ics"', "BEGIN:VCALENDAR")


@pytest.mark.parametrize(("body", "names"), [
    (_multi("mixed", _multi("related", _multi("alternative", _TEXT, _HTML), _LOGO), _PDF), ["invoice.pdf"]),  # Outlook, Gmail
    (_multi("mixed", _multi("alternative", _TEXT, _multi("related", _HTML, _LOGO)), _PDF), ["invoice.pdf"]),  # Thunderbird
    (_multi("mixed", _multi("related", _HTML, _LOGO), _PDF), ["invoice.pdf"]),
    (_multi("mixed", _multi("alternative", _TEXT, _HTML, _CALENDAR), _PDF), ["invoice.pdf", "invite.ics"]),
    (_multi("alternative", _TEXT, _multi("related", _HTML, _LOGO)), []),
    (_multi("related", _multi("alternative", _TEXT, _HTML), _LOGO), ["logo.png"]),  # as it has been: beside the text
    (_multi("mixed", _multi("related", _HTML, _LOGO.replace("inline", "attachment")), _PDF), ["invoice.pdf", "logo.png"])])
def test_the_first_file_of_a_mail_is_the_one_beside_its_text(body, names):
    """attachment_1, by which a workflow knows it, was the picture of the signature, and every mail of a company had a file
    (review of the audit's changes)."""
    assert [one.name for one in mailitem.read((_HEAD + body).encode())[1]] == names


def test_a_bounce_and_an_invitation_keep_what_they_say():
    failed = "Reporting-MTA: dns; x\r\n\r\nFinal-Recipient: rfc822; a@b.cz\r\nAction: failed\r\n"
    inner = f"Content-Type: message/rfc822\r\n\r\n{_HEAD}{_multi('mixed', _TEXT, _PDF)}"
    _fields, attachments = mailitem.read((_HEAD + _multi("report", _TEXT, _part("message/delivery-status", failed), inner)).encode())
    status, original = attachments
    assert status.mime == "message/delivery-status" and b"Action: failed" in status.data and b"Reporting-MTA" in status.data
    assert original.name == "message.eml" and base64.b64encode(_INVOICE) in original.data
    invitation = _multi("alternative", _TEXT, _HTML, _part('text/calendar; name="invite.ics"', "BEGIN:VCALENDAR"))
    _fields, attachments = mailitem.read((_HEAD + invitation).encode())
    assert [(one.name, one.mime) for one in attachments] == [("invite.ics", "text/calendar")]


def test_a_mail_of_text_alone_has_no_file():
    for body in (_TEXT, _HTML, _multi("alternative", _TEXT, _HTML)):
        assert mailitem.read((_HEAD + body).encode())[1] == []
