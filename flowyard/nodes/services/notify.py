# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notify (plan 30; the owner, 3. 12.): one message each time the step runs, to the channels ticked: e-mail,
Telegram, Discord and ntfy, each through a credential of its own; never the instance's mail server (Settings → Email),
which is the instance's own, for invitations and passwords (the owner, 3. 12.). The title and text
take the run's data of the first item. A channel that fails leaves the others; the step fails naming it, unless told
to go on. The items go on with what was sent where; never a secret in what it says."""
from __future__ import annotations

from email.errors import HeaderParseError
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Any

from ...credentials.runtime import NTFY_SERVER, mask
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net import client as http
from ..base import NodeType, StepContext
from ..steps import REQUEST_MESSAGES, _timeout
from . import chat
from .email import BAD_ADDRESS, _addresses, deliver

CHANNELS = ["email", "telegram", "discord", "ntfy"]
PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "max": 5}
NO_CHANNEL = N_("Tick a channel.")
NO_TEXT = N_("Fill in the text.")
NO_RECIPIENT = N_("The e-mail has nobody to go to.")
NO_MAIL_ACCOUNT = N_("Choose an e-mail account.")
NOT_EVERY_CHANNEL = N_("Not every channel took the message: {detail}")
NAMES = {"email": "E-mail", "telegram": "Telegram", "discord": "Discord", "ntfy": "ntfy"}


def _email(ctx: StepContext, title: str, text: str) -> str | None:
    """The addresses the server refused while it took the others (review M5), or None."""
    to = _addresses(ctx.param("email_to", 0))
    if not to:
        raise StepFailed(NO_RECIPIENT)
    if (ctx.node.get("credentials") or {}).get("smtp") is None:
        raise StepFailed(NO_MAIL_ACCOUNT)
    values = ctx.credential("smtp")
    message = EmailMessage()
    sender = str(values.get("from") or values.get("user") or "")
    try:
        message["From"] = sender
        if not message["From"].addresses:
            raise ValueError("no sender")
    except (ValueError, IndexError, HeaderParseError):
        raise StepFailed(BAD_ADDRESS, address=sender[:200]) from None
    try:
        message["To"] = to
    except (ValueError, IndexError, HeaderParseError):
        raise StepFailed(NO_RECIPIENT) from None
    message["Subject"] = " ".join(title.split())
    message["Date"] = format_datetime(ctx.run.clock())
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2].strip(" <>") or "flowyard.invalid")
    message.set_content(text)
    refused = deliver(ctx, values, message, [one.addr_spec for one in to])
    return ", ".join(sorted(refused))[:300] if refused else None


def _telegram(ctx: StepContext, title: str, text: str) -> None:
    token = str(ctx.credential("telegram").get("token", ""))
    body = {"chat_id": str(ctx.param("chat_id", 0) or "").strip(), "text": f"{title}\n\n{text}" if title else text}
    chat._send(ctx, 0, "Telegram", f"{chat.TELEGRAM_API}/bot{token}/sendMessage", body, [token], slot="telegram")


def _discord(ctx: StepContext, title: str, text: str) -> None:
    address = str(ctx.credential("discord").get("webhook_url", ""))
    body = {"content": f"**{title}**\n{text}" if title else text}
    chat._send(ctx, 0, "Discord", address + ("&" if "?" in address else "?") + "wait=true", body, [address],
               slot="discord")


def _ntfy(ctx: StepContext, title: str, text: str) -> None:
    """JSON to the server's root: a title in any language (a header would not carry it)."""
    values = ctx.credential("ntfy")
    token = str(values.get("token") or "")
    server = str(values.get("server") or NTFY_SERVER).rstrip("/")
    body: dict[str, Any] = {"topic": values.get("topic"), "title": title, "message": text,
                            "priority": PRIORITIES.get(str(ctx.param("priority", 0) or "default"), 3)}
    headers = [("Authorization", f"Bearer {token}")] if token else []
    try:
        answer = http.send("POST", server + "/", params=[], headers=headers, json_body=body,
                           timeout=_timeout(30, ctx.run.deadline), allowed=ctx.run.allowed_hosts, form="json",
                           to_file=ctx.run.save_file, secret_headers=("Authorization",) if token else ())
    except http.RequestFailed as failed:
        raise StepFailed(REQUEST_MESSAGES[failed.kind], **mask(failed.values, [token] if token else [])) from None
    if answer.status >= 400:
        raise StepFailed(chat.REFUSED, service="ntfy", detail=f"HTTP {answer.status}")


SENDERS = {"email": _email, "telegram": _telegram, "discord": _discord, "ntfy": _ntfy}


class Notify(NodeType):
    type = "notify"
    label = N_("Notify")
    description = N_("Sends one message to the channels you tick: e-mail, Telegram, Discord or ntfy.")
    group = "action"
    # each shown only while its channel is ticked (the owner, 4. 12.), as the fields of the channels
    credential_slots = [
        {"name": "smtp", "label": N_("E-mail account"), "types": ["smtp"], "shown_when": {"channels": ["email"]}},
        {"name": "telegram", "label": N_("Telegram bot"), "types": ["telegram"], "shown_when": {"channels": ["telegram"]}},
        {"name": "discord", "label": N_("Discord webhook"), "types": ["discord"], "shown_when": {"channels": ["discord"]}},
        {"name": "ntfy", "label": N_("ntfy"), "types": ["ntfy"], "shown_when": {"channels": ["ntfy"]}},
    ]
    params = [
        {"name": "channels", "label": N_("Channels"), "kind": "choices", "choices": list(CHANNELS),
         "choice_labels": {"email": N_("E-mail"), "telegram": N_("Telegram"), "discord": N_("Discord"),
                           "ntfy": N_("ntfy (phone notifications)")}, "default": "email"},
        {"name": "title", "label": N_("Title"), "kind": "text", "default": ""},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "required": True, "lines": 4,
         "hint": N_("{{ }} takes the run's data of the first item.")},
        {"name": "email_to", "label": N_("E-mail to"), "kind": "text", "default": "",
         "shown_when": {"channels": ["email"]}, "hint": N_("Addresses separated by commas.")},
        {"name": "chat_id", "label": N_("Chat ID"), "kind": "text", "default": "", "shown_when": {"channels": ["telegram"]}},
        {"name": "priority", "label": N_("Priority in ntfy"), "kind": "choice", "choices": list(PRIORITIES),
         "choice_labels": {"min": N_("Lowest"), "low": N_("Low"), "default": N_("Normal"), "high": N_("High"),
                           "max": N_("Highest")}, "default": "default", "shown_when": {"channels": ["ntfy"]}},
        {"name": "go_on", "label": N_("Go on when a channel fails"), "kind": "switch", "default": False},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        ticked, title, text = message(ctx)
        said, failed = send(ctx, ticked, title, text)
        if failed and ctx.param("go_on", 0) not in (True, "true"):
            raise StepFailed(NOT_EVERY_CHANNEL, detail="; ".join(failed)[:500])
        return {"main": [{**item, "json": {**item.get("json", {}), "notify": said}} for item in ctx.items]}


def message(ctx: StepContext) -> tuple[list[str], str, str]:
    """The channels ticked, the title and the text of the message (Notify's, and Approval's and Form's)."""
    ticked = [one.strip() for one in str(ctx.param("channels", 0) or "").split(",") if one.strip() in SENDERS]
    if not ticked:
        raise StepFailed(NO_CHANNEL)
    title, text = str(ctx.param("title", 0) or ""), str(ctx.param("text", 0) or "")
    if not text.strip():
        raise StepFailed(NO_TEXT)
    return ticked, title, text


def send(ctx: StepContext, ticked: list[str], title: str, text: str, kept_key: str = "sent") -> tuple[dict[str, str],
                                                                                                  list[str]]:
    """Send on each channel ticked: what was said of each, and the failures in words. A Retry sends again only where
    it failed (review I3): the channels that took it are kept in ctx.kept[kept_key] (Approval keeps its reminder's
    apart)."""
    said: dict[str, str] = {}
    failed: list[str] = []
    sent = ctx.kept[kept_key] = set(ctx.kept.get(kept_key) or ())  # a list after a resume (plan 35)
    for channel in ticked:
        detail, refused = (None, None) if channel in sent else _failure(ctx, channel, title, text)
        if detail is None:
            said[channel] = f"sent; refused: {refused}" if refused else "sent"
            sent.add(channel)
        else:
            said[channel] = f"failed: {detail}"
            failed.append(f"{NAMES[channel]}: {detail}")
    return said, failed


def _failure(ctx: StepContext, channel: str, title: str, text: str) -> tuple[str | None, str | None]:
    """Send on one channel: (None, what it refused of the message, if anything) when it took it, else (what went
    wrong, None); never a secret."""
    try:
        return None, SENDERS[channel](ctx, title, text)
    except StepFailed as refused:
        return mask(_words(refused), []), None
    except Exception as error:  # noqa: BLE001 - said by its kind only: its words could carry a secret
        return type(error).__name__, None


def _words(refused: StepFailed) -> str:
    try:
        return refused.message.format(**refused.values)
    except (KeyError, IndexError, ValueError):
        return refused.message


STEPS: tuple[type[NodeType], ...] = (Notify,)
