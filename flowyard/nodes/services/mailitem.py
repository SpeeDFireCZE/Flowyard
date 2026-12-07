# SPDX-License-Identifier: AGPL-3.0-or-later
"""A mail as an item (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 2): its sender and
recipients ({"name", "address"}), subject, date (ISO 8601), Message-ID, text and HTML (each cut at MAX_BODY),
and its attachments as files of the run within their caps (those that do not fit are named). A mail is data
from anyone: no header, body or name of it may break the step (review of plan 23: one the parser cannot read
gives its headers and `unreadable`, raw UTF-8 names are read as UTF-8, no NUL or lone surrogate reaches a run,
headers and the list of addresses are capped, a part's type is a type or application/octet-stream); the HTML
is only text."""
from __future__ import annotations

import dataclasses
import email
import email.policy
import io
import re
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser
from email.utils import getaddresses
from typing import Any, Callable

from ...files import FileTooLarge, RunFilesFull, clean_name

MAX_BODY = 2**20  # characters of the text and of the HTML each
MAX_HEADER = 1000  # characters of a header (a subject, a name, a Message-ID)
MAX_ADDRESSES = 100  # of To, Cc or Reply-To
MIME = re.compile(r"[a-z0-9!#$&^_.+-]{1,64}/[a-z0-9!#$&^_.+-]{1,127}")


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


def _text_of(part: Message) -> str:
    try:
        return _clean(part.get_content())
    except Exception:  # noqa: BLE001 - an unknown charset: its bytes as UTF-8, with replacements
        payload = part.get_payload(decode=True)
        return _clean(payload.decode("utf-8", "replace")) if isinstance(payload, bytes) else ""


def _body(message: EmailMessage, kind: str) -> str:
    try:
        part = message.get_body(preferencelist=(kind,))
    except Exception:  # noqa: BLE001
        part = None
    return _text_of(part) if part is not None else ""


def _attachments(message: EmailMessage) -> list[Attachment]:
    found = []
    try:
        parts = list(message.iter_attachments())
    except Exception:  # noqa: BLE001 - no multipart: no attachments
        parts = []
    for part in parts:
        mime = _clean(part.get_content_type()).lower()
        mime = mime if MIME.fullmatch(mime) else "application/octet-stream"
        try:
            if mime == "message/rfc822":
                inner = part.get_payload(0) if part.is_multipart() else None
                data = inner.as_bytes() if inner is not None else b""
                name = part.get_filename() or "message.eml"
            else:
                payload = part.get_payload(decode=True)
                data = payload if isinstance(payload, bytes) else b""
                name = part.get_filename() or "attachment"
        except Exception:  # noqa: BLE001 - a part too deep or broken to write out: left out, the mail goes on
            continue
        found.append(Attachment(clean_name(_one_line(name)) or "attachment", mime, data))
    return found


def _headers_only(raw: bytes) -> dict[str, Any]:
    """What a mail the parser cannot read gives: its headers as far as they go, `unreadable` (review of plan 23,
    C1: one such mail stopped its mailbox for good)."""
    try:
        message = BytesHeaderParser(policy=email.policy.compat32).parsebytes(raw)
    except Exception:  # noqa: BLE001 - not even its headers: an empty mail
        message = Message()
    sender = _addresses(message, "from")
    return {"from": sender[0] if sender else {"name": "", "address": ""}, "to": _addresses(message, "to"),
            "cc": _addresses(message, "cc"), "reply_to": _addresses(message, "reply-to"),
            "subject": _header(message, "subject"), "date": "", "message_id": _header(message, "message-id"),
            "text": "", "html": "", "unreadable": True}


def read(raw: bytes) -> tuple[dict[str, Any], list[Attachment]]:
    """The fields of the mail `raw` (its item's json, attachments still to save) and its attachments; never an
    error: a mail the parser cannot read gives its headers (`unreadable`)."""
    try:
        return _read(raw)
    except Exception:  # noqa: BLE001 - RecursionError of a mail nested a thousand times, and the like
        return _headers_only(raw), []


def _read(raw: bytes) -> tuple[dict[str, Any], list[Attachment]]:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    sender = _addresses(message, "from")
    fields: dict[str, Any] = {
        "from": sender[0] if sender else {"name": "", "address": ""},
        "to": _addresses(message, "to"), "cc": _addresses(message, "cc"), "reply_to": _addresses(message, "reply-to"),
        "subject": _header(message, "subject"), "date": _date(message), "message_id": _header(message, "message-id"),
        "text": _body(message, "plain"), "html": _body(message, "html")}
    cut = [name for name in ("text", "html") if len(fields[name]) > MAX_BODY]
    for name in cut:
        fields[name] = fields[name][:MAX_BODY]
    if cut:
        fields["cut"] = cut
    return fields, _attachments(message)


def item(fields: dict[str, Any], attachments: list[Attachment], save: Callable[..., Any], *,
         with_files: bool = True) -> dict[str, Any]:
    """The item of a mail: its attachments saved through `save(stream, name, mime)` (the run's caps; those
    that do not fit are named in attachments_left_out); `with_files` off: only named."""
    listed: list[dict[str, Any]] = []
    binary: dict[str, Any] = {}
    left_out: list[str] = []
    for number, one in enumerate(attachments, 1):
        entry: dict[str, Any] = {"name": one.name, "mime": one.mime, "size": len(one.data)}
        if with_files:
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
