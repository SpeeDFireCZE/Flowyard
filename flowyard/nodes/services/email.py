# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send email (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 2): one email for each item over the
SMTP of its credential (TLS, STARTTLS or none), with files of the item as attachments. Addresses may carry a
name ("Name" <address>); recipients the server refused are said in the item."""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ...net import smtp
from ..base import NodeType, StepContext
from ..values import names, text
from . import address, connected, port_of, seconds_left

BAD_ADDRESS = N_("“{address}” is no email address.")
NO_RECIPIENT = N_("The email has nobody to go to.")
TOO_BIG = N_("The attachments are larger than {mb} MB.")
MAX_ATTACHED = 25 * 2**20


def addresses(given: Any) -> list[smtp.Address]:
    try:
        return smtp.addresses(given)
    except smtp.BadAddress as bad:
        raise StepFailed(BAD_ADDRESS, address=cut(str(bad), 200)) from None


def letter(ctx: StepContext, values: Any, to: list[smtp.Address], subject: str, body: str, **more: Any) -> EmailMessage:
    """A mail from the sender of the credential `values` (smtp.letter, `more` as there)."""
    try:
        return smtp.letter(smtp.sender(values.get("from")), to, subject, body, at=ctx.run.clock(), **more)
    except smtp.BadAddress as bad:
        raise StepFailed(BAD_ADDRESS, address=cut(str(bad), 200)) from None


def deliver(ctx: StepContext, values: Any, message: EmailMessage, recipients: list[smtp.Address]) -> list[str]:
    """Send `message` over the SMTP of the credential `values` (TLS, STARTTLS or none): the recipients the server
    refused; StepFailed in the server's words (Send email; Notify, plan 30)."""
    security = values.get("security") or "starttls"
    port = port_of(values, smtp.DEFAULT_PORTS.get(security, 25))
    pinned = address(ctx, values["host"], port)
    with connected(ctx, values, (smtplib.SMTPException, OSError)) as held:
        return smtp.deliver(held, message, [one.addr_spec for one in recipients], security=security, host=values["host"],
                            port=port, pinned=pinned, user=values.get("user", ""), password=values.get("password", ""),
                            timeout=seconds_left(ctx))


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
        {"name": "html", "label": N_("HTML"), "kind": "text", "default": "", "lines": 8, "code": True, "max": 100_000,
         "hint": N_("Optional: the same in HTML. A value from an item goes in as it is: put a stranger's through the "
                    "filter e.")},
        {"name": "attachments", "from_input": "file", "several": True,
         "label": N_("Files of the item"), "kind": "text", "default": "",
         "hint": N_("Their names in the item, separated by commas.")},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("smtp")
        to, cc, bcc = (addresses(ctx.param(name, index)) for name in ("to", "cc", "bcc"))
        if not to + cc + bcc:
            raise StepFailed(NO_RECIPIENT)
        message = letter(ctx, values, to, text(ctx.param("subject", index)), text(ctx.param("text", index)), cc=cc,
                         html=text(ctx.param("html", index)))
        size = 0
        for name in names(ctx.param("attachments", index)):
            ref, opened = ctx.open(item, name)
            with opened:
                size += ref.size
                if size > MAX_ATTACHED:
                    raise StepFailed(TOO_BIG, mb=MAX_ATTACHED // 2**20)
                content = opened.read()
            main, _, sub = (ref.mime or "").partition("/")
            if not sub or main in ("message", "multipart"):  # a mail in a mail is never base64 (RFC 2046): as a file
                main, sub = "application", "octet-stream"
            message.add_attachment(content, maintype=main, subtype=sub, filename=ref.name)
        refused = deliver(ctx, values, message, to + cc + bcc)
        said = {"to": [str(one) for one in to], "cc": [str(one) for one in cc], "message_id": str(message["Message-ID"]),
                "refused": refused}  # those the server did not take (all of them: the step fails)
        return {"main": [{**item, "json": {**item.get("json", {}), "email": said}}]}


STEPS: tuple[type[NodeType], ...] = (SendEmail,)
