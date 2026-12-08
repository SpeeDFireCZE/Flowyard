# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send email (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 2): one email for each item over the
SMTP of its credential (TLS, STARTTLS or none), with files of the item as attachments. Addresses may carry a
name ("Name" <address>); recipients the server refused are said in the item."""
from __future__ import annotations

import smtplib
import socket
import ssl
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid
from typing import Any

from ...engine import StepFailed
from ...files import FileRef
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from ..steps import FILE_GONE
from . import address, failure, port_of, seconds_left

BAD_ADDRESS = N_("“{address}” is no email address.")
NO_RECIPIENT = N_("The email has nobody to go to.")
NO_FILE = N_("The item has no file “{name}”.")
TOO_BIG = N_("The attachments are larger than {mb} MB.")
MAX_ATTACHED = 25 * 2**20


def _addresses(text: Any) -> list[Address]:
    """The addresses of a field, separated by commas (or semicolons): a bare address, <address> or "Name"
    <address>; StepFailed for anything else (a line break, an address with no domain)."""
    text = str(text or "").strip()
    if not text:
        return []
    if any(sign in text for sign in "\r\n"):
        raise StepFailed(BAD_ADDRESS, address=text[:200])
    found = []
    for name, spec in getaddresses([text.replace(";", ",")]):  # strict: ("", "") for what is no address
        local, at, domain = spec.rpartition("@")
        if not (local and at and domain) or "@" in local:
            raise StepFailed(BAD_ADDRESS, address=(name or spec or text)[:200])
        try:
            found.append(Address(display_name=name, addr_spec=spec))
        except (ValueError, IndexError, HeaderParseError):
            raise StepFailed(BAD_ADDRESS, address=spec[:200]) from None
    return found


def _client(kind: str, host: str, port: int, pinned: str, timeout: float) -> smtplib.SMTP:
    """An SMTP client that connects to the checked address `pinned`, with `host` for TLS's name."""
    base = smtplib.SMTP_SSL if kind == "tls" else smtplib.SMTP

    class Pinned(base):  # type: ignore[misc, valid-type]
        def _get_socket(self, _host: str, _port: int, timeout: float) -> socket.socket:
            sock = socket.create_connection((pinned, _port), timeout)
            if kind == "tls":
                return self.context.wrap_socket(sock, server_hostname=self._host)
            return sock

    if kind == "tls":
        return Pinned(host, port, timeout=timeout, context=ssl.create_default_context())
    return Pinned(host, port, timeout=timeout)


def deliver(ctx: StepContext, values: Any, message: EmailMessage, recipients: list[str]) -> dict[str, Any]:
    """Send `message` over the SMTP of the credential `values` (TLS, STARTTLS or none): the recipients the server
    refused; StepFailed in the server's words (Send email; Notify, plan 30)."""
    security = values.get("security") or "starttls"
    port = port_of(values, {"tls": 465, "starttls": 587}.get(security, 25))
    pinned = address(ctx, values["host"], port)
    try:
        with _client(security, values["host"], port, pinned, seconds_left(ctx)) as client:
            if security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if values.get("user"):
                client.login(values["user"], values.get("password", ""))
            return client.send_message(message, from_addr=str(message["From"].addresses[0].addr_spec),
                                       to_addrs=recipients)
    except (smtplib.SMTPException, OSError, ssl.SSLError) as error:
        raise failure(error) from None


class SendEmail(NodeType):
    type = "sendEmail"
    section = "email"
    label = N_("Send email")
    description = N_("Sends an email for each item over SMTP.")
    group = "action"
    credential_slots = [{"name": "smtp", "label": N_("Email account"), "types": ["smtp"]}]
    params = [
        {"name": "to", "label": N_("To#of an email"), "kind": "text", "default": "", "required": True,
         "hint": N_("Addresses separated by commas.")},
        {"name": "cc", "label": N_("Copy#of an email"), "kind": "text", "default": ""},
        {"name": "bcc", "label": N_("Blind copy"), "kind": "text", "default": ""},
        {"name": "subject", "label": N_("Subject"), "kind": "text", "default": ""},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "lines": 8},
        {"name": "html", "label": N_("HTML"), "kind": "text", "default": "", "lines": 8, "code": True,
         "hint": N_("Optional: the same in HTML.")},
        {"name": "attachments", "from_input": "file", "several": True,
         "label": N_("Files of the item"), "kind": "text", "default": "",
         "hint": N_("Their names in the item, separated by commas.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("smtp")
        to, cc, bcc = (_addresses(ctx.param(name, index)) for name in ("to", "cc", "bcc"))
        if not to + cc + bcc:
            raise StepFailed(NO_RECIPIENT)
        sender = values.get("from") or values.get("user", "")
        message = EmailMessage()
        try:
            message["From"] = sender
            message["To"] = to
            if cc:
                message["Cc"] = cc
        except (ValueError, IndexError, HeaderParseError):
            raise StepFailed(BAD_ADDRESS, address=sender[:200]) from None
        message["Subject"] = " ".join(str(ctx.param("subject", index) or "").split())  # one line
        message["Date"] = format_datetime(ctx.run.clock())
        message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2].strip(" <>") or "flowyard.invalid")
        message.set_content(str(ctx.param("text", index) or ""))
        if ctx.param("html", index):
            message.add_alternative(str(ctx.param("html", index)), subtype="html")
        size = 0
        for name in [one.strip() for one in str(ctx.param("attachments", index) or "").split(",") if one.strip()]:
            ref = (item.get("binary") or {}).get(name)
            if not isinstance(ref, dict):
                raise StepFailed(NO_FILE, name=name)
            ref = FileRef.from_json(ref)
            size += ref.size
            if size > MAX_ATTACHED:
                raise StepFailed(TOO_BIG, mb=MAX_ATTACHED // 2**20)
            try:
                with ctx.run.open_file(ref) as opened:
                    content = opened.read()
            except FileNotFoundError:
                raise StepFailed(FILE_GONE, name=name) from None
            main, _, sub = (ref.mime or "application/octet-stream").partition("/")
            message.add_attachment(content, maintype=main or "application", subtype=sub or "octet-stream",
                                   filename=ref.name)
        refused = deliver(ctx, values, message, [one.addr_spec for one in to + cc + bcc])
        said = {"to": [str(one) for one in to], "cc": [str(one) for one in cc], "message_id": str(message["Message-ID"]),
                "refused": sorted(refused)}  # those the server did not take (all of them: the step fails)
        return {"main": [{**item, "json": {**item.get("json", {}), "email": said}}]}


STEPS: tuple[type[NodeType], ...] = (SendEmail,)
