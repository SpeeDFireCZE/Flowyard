# SPDX-License-Identifier: AGPL-3.0-or-later
"""A mail as an item (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 2): its sender and
recipients ({"name", "address"}), subject, date (ISO 8601), Message-ID, text and HTML (each cut at MAX_BODY),
and its attachments as files of the run within their caps (those that do not fit are named). A mail is data
from anyone: no header, body or name of it may break the step (review of plan 23: one the parser cannot read
gives its headers and `unreadable`, raw UTF-8 names are read as UTF-8, no NUL or lone surrogate reaches a run,
headers and the list of addresses are capped, a part's type is a type or application/octet-stream); the HTML
is only text."""
from __future__ import annotations

import contextlib
import dataclasses
import email.policy
import io
import re
from collections.abc import Callable, Iterator
from email.message import EmailMessage, Message
from email.parser import BytesFeedParser, BytesHeaderParser
from email.utils import getaddresses
from typing import Any

from ... import charsets
from ...engine.alike import trimmed
from ...files import FileTooLarge, RunFilesFull, clean_name

MAX_BODY = 2**20  # characters of the text and of the HTML each
MAX_HEADER = 1000  # characters of a header (a subject, a name, a Message-ID)
MAX_ADDRESSES = 100  # of To, Cc or Reply-To
MAX_RAW_HEADER = 16 * 2**10  # of a header as it came: the parser's time grows by the square of its length
MAX_HEADERS = 2**20  # of all of them, its parts' too; a mail of more, or of more parts, gives its headers only
MAX_PARTS = 1000
MAX_NESTED = 60  # parts in parts: each line is held against the boundary of every one it is in
MAX_LINES = 1_500_000  # one of 25 MB of files has some 350 000
MAX_LOOKS = 5_000_000  # at them, each as often as it is held against a boundary: some seconds of work
A_HEADER = 40  # characters each counts for beside its own: 26 000 of them, "a:" and nothing more, are too much
MAX_FILES = 100  # attachments kept as files, the others named
PIECE = 2**16  # what the parser is given at a time
END_OF_HEADERS = re.compile(rb"\r?\n\r?\n")
MIME = re.compile(r"[a-z0-9!#$&^_.+-]{1,64}/[a-z0-9!#$&^_.+-]{1,127}")


class _TooMuch(Exception):
    pass


class _Policy(email.policy.EmailPolicy):
    """The parser's own, its headers counted and cut before anything reads them."""

    spend = staticmethod(lambda what, amount: None)

    def header_source_parse(self, sourcelines: list[str]) -> tuple[str, str]:
        name, value = super().header_source_parse(sourcelines)
        self.spend("headers", len(name) + len(value) + A_HEADER)
        return name, value[:MAX_RAW_HEADER]


def _parsed(raw: bytes) -> EmailMessage:
    """The mail with its parts, each an object that may become a file; _TooMuch past what one mail may cost: 25 MB of empty
    lines inside eight hundred parts kept a mailbox at work for twenty minutes (last review of the audit)."""
    left, lines = {"headers": MAX_HEADERS, "parts": MAX_PARTS}, raw.count(b"\n") + raw.count(b"\r") - raw.count(b"\r\n")

    def spend(what: str, amount: int) -> None:
        left[what] -= amount
        if left[what] < 0:
            raise _TooMuch()

    def part(policy: Any = None) -> EmailMessage:
        spend("parts", 1)
        inside = len(parser._msgstack) + 1  # the parser's own count of the parts that are open
        if inside > MAX_NESTED or lines > MAX_LINES or lines * inside > MAX_LOOKS:
            raise _TooMuch()
        return EmailMessage(policy)

    parser = BytesFeedParser(policy=_Policy(message_factory=part, spend=spend))
    for at in range(0, len(raw), PIECE):
        parser.feed(raw[at:at + PIECE])
    return parser.close()  # type: ignore[return-value]


@dataclasses.dataclass(frozen=True)
class Attachment:
    name: str
    mime: str
    data: bytes


def _clean(text: Any) -> str:
    """Text a run can keep: bytes the parser kept as surrogates (raw UTF-8 of RFC 6532) read as UTF-8, any other
    lone surrogate and NUL gone."""
    text = str(text or "")
    try:
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeEncodeError:
        text = text.encode("utf-8", "replace").decode("utf-8", "replace")
    return text.replace("\x00", "")


def _one_line(text: Any) -> str:
    return " ".join(_clean(text).split())[:MAX_HEADER]


def _header(message: Message, name: str) -> str:
    try:
        return _one_line(message.get(name, ""))
    except Exception:  # noqa: BLE001 - a header no parser makes sense of: a mail is anyone's data
        try:
            raw = message.get_all(name, failobj=[])
            return _one_line(" ".join(str(one) for one in raw))
        except Exception:  # noqa: BLE001
            return ""


def _addresses(message: Message, name: str) -> list[dict[str, str]]:
    try:
        header = message.get(name)
        if header is None:
            return []
        if hasattr(header, "addresses"):
            return [{"name": _one_line(one.display_name), "address": _one_line(one.addr_spec)}
                    for one in header.addresses if one.addr_spec and one.addr_spec != "<>"][:MAX_ADDRESSES]
    except Exception:  # noqa: BLE001 - fall back to the plain parser below
        pass
    found = getaddresses([_header(message, name)])
    return [{"name": _one_line(display), "address": _one_line(address)}
            for display, address in found if "@" in address][:MAX_ADDRESSES]


def _date(message: Message) -> str:
    try:
        header = message.get("date")
        moment = getattr(header, "datetime", None)
        return moment.isoformat() if moment is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _text_of(part: Message | None) -> str:
    payload = part.get_payload(decode=True) if part is not None else None
    if not isinstance(payload, bytes):
        return ""
    return trimmed(_clean(payload.decode(charsets.of_text(part.get_content_charset() or "utf-8") or "utf-8", "replace")))


def _body(message: EmailMessage, kind: str) -> Message | None:
    """The part that is the mail's text, or its HTML."""
    try:
        return message.get_body(preferencelist=(kind,))
    except Exception:  # noqa: BLE001
        return None


def _in_the_text(part: Message) -> bool:
    """Whether a part of a multipart/related is a picture the text shows (a signature's logo), no file of its own."""
    try:
        return part.get_content_maintype() == "image" and "content-id" in part and part.get_content_disposition() != "attachment"
    except Exception:  # noqa: BLE001 - a header no parser makes sense of
        return False


def _held(message: Message) -> Iterator[Message]:
    """The parts that hold something, in the mail's order: what is made of parts is none, a mail in a mail is one, a picture
    inside the text none."""
    waiting = [message]
    while waiting:
        part = waiting.pop()
        if part.is_multipart() and part.get_content_maintype() != "message":
            related = part.get_content_subtype() == "related"
            waiting.extend(one for one in reversed(part.get_payload()) if not (related and _in_the_text(one)))
        else:
            yield part


def _files(message: EmailMessage) -> list[Message]:
    """The parts in the order they are numbered: first those that stand beside the text, since a workflow knows a file by its
    number only (attachment_1), then what a part holds deeper."""
    beside: list[Message] = []
    with contextlib.suppress(Exception):  # a mail the library cannot take apart
        beside = [part for one in message.iter_attachments() for part in _held(one)]
    there = set(map(id, beside))
    return [*beside, *(part for part in _held(message) if id(part) not in there)]


def _attachments(message: EmailMessage, bodies: tuple[Message | None, ...]) -> list[Attachment]:
    """Every part but the mail's text and its HTML, however deep: a signed mail, one of Apple Mail and one a list added its
    footer to hold their files inside a part, a scanner's mail is the file itself (audit of 24. 12. 2026: their files were
    lost without a word)."""
    found = []
    for part in _files(message):
        if any(part is body for body in bodies):
            continue
        mime = _clean(part.get_content_type()).lower()
        mime = mime if MIME.fullmatch(mime) else "application/octet-stream"
        try:
            if part.is_multipart():  # message/rfc822 a mail, message/delivery-status blocks of headers
                data = b"".join(inner.as_bytes() for inner in part.get_payload())
            else:
                payload = part.get_payload(decode=True)
                data = payload if isinstance(payload, bytes) else b""
            name = part.get_filename() or ("message.eml" if mime == "message/rfc822" else "attachment")
        except Exception:  # noqa: BLE001 - a part too deep or broken to write out: left out, the mail goes on
            continue
        found.append(Attachment(clean_name(_one_line(name)) or "attachment", mime, data))
    return found


def _headers(message: Message) -> dict[str, Any]:
    sender = _addresses(message, "from")
    return {"from": sender[0] if sender else {"name": "", "address": ""}, "to": _addresses(message, "to"),
            "cc": _addresses(message, "cc"), "reply_to": _addresses(message, "reply-to"),
            "subject": _header(message, "subject"), "date": _date(message), "message_id": _header(message, "message-id")}


def _headers_only(raw: bytes) -> dict[str, Any]:
    """What a mail the parser cannot read gives: its headers as far as they go, `unreadable` (review of plan 23,
    C1: one such mail stopped its mailbox for good)."""
    head = raw[:MAX_HEADERS]
    end = END_OF_HEADERS.search(head)
    try:
        message = BytesHeaderParser(policy=email.policy.compat32).parsebytes(head[:end.end()] if end else head)
    except Exception:  # noqa: BLE001 - not even its headers: an empty mail
        message = Message()
    return {**_headers(message), "text": "", "html": "", "unreadable": True}


def read(raw: bytes) -> tuple[dict[str, Any], list[Attachment]]:
    """The fields of the mail `raw` (its item's json, attachments still to save) and its attachments; never an
    error: a mail the parser cannot read gives its headers (`unreadable`)."""
    try:
        return _read(raw)
    except Exception:  # noqa: BLE001 - RecursionError of a mail nested a thousand times, and the like
        return _headers_only(raw), []


def _read(raw: bytes) -> tuple[dict[str, Any], list[Attachment]]:
    message = _parsed(raw)
    text, html = _body(message, "plain"), _body(message, "html")
    fields = {**_headers(message), "text": _text_of(text), "html": _text_of(html)}
    cut = [name for name in ("text", "html") if len(fields[name]) > MAX_BODY]
    for name in cut:
        fields[name] = fields[name][:MAX_BODY]
    if cut:
        fields["cut"] = cut
    return fields, _attachments(message, (text, html))


def item(fields: dict[str, Any], attachments: list[Attachment], save: Callable[..., Any], *,
         with_files: bool = True) -> dict[str, Any]:
    """The item of a mail: its attachments saved through `save(stream, name, mime)` (the run's caps; those
    that do not fit, and those past MAX_FILES, are named in attachments_left_out); `with_files` off: only named."""
    listed: list[dict[str, Any]] = []
    binary: dict[str, Any] = {}
    left_out: list[str] = []
    for number, one in enumerate(attachments, 1):
        entry: dict[str, Any] = {"name": one.name, "mime": one.mime, "size": len(one.data)}
        if with_files and number > MAX_FILES:
            left_out.append(one.name)
        elif with_files:
            try:
                ref = save(io.BytesIO(one.data), one.name, one.mime)
            except (FileTooLarge, RunFilesFull):
                left_out.append(one.name)
            else:
                entry["file"] = f"attachment_{number}"
                binary[entry["file"]] = ref.to_json()
        listed.append(entry)
    json = {**fields, "attachments": listed}
    if left_out:
        json["attachments_left_out"] = left_out
    return {"json": json, "binary": binary} if binary else {"json": json}
