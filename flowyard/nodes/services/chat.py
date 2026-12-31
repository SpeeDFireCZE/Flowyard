# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telegram and Discord: send a message (the owner, 3. 12.). Each item sends one message through HTTP Request's
client (its guard and limits) with a credential of the service: a bot's token (Telegram) or a channel's webhook
address (Discord), both secret values that go only to the service's own hosts (credentials.runtime.FIXED_HOSTS).
The service's answer goes on with the item; a refusal is said in the service's words, never with the secret."""
from __future__ import annotations

from typing import Any

from ...credentials.runtime import secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net.hosts import host_of
from ..base import CALL_SECONDS, NodeType, StepContext
from ..values import text as as_text
from . import refusal

TELEGRAM_API = "https://api.telegram.org"  # the tests point it at a server of their own
NO_TEXT = N_("Fill in the text.")
NO_CHAT = N_("Fill in the chat ID.")
REFUSED = N_("{service} refused the message: {detail}")
NOT_ITS_HOST = N_("The credential “{name}” goes only to {service}.")
FORMATS = {"markdown": "MarkdownV2", "markdown_old": "Markdown", "html": "HTML"}


def _send(ctx: StepContext, values: Any, service: str, url: str, body: dict[str, Any], seconds: Any, taken: str) -> Any:
    """POST `body` to `url` (a host of the credential's own), the answer's JSON; StepFailed in the service's words. `taken`:
    the field only the service's own answer has: a proxy's "200 OK" page is no message sent."""
    if host_of(url) not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_HOST, name=values.name, service=service)
    answer = ctx.call("POST", url, seconds=seconds, hidden=secrets_of(values), json_body=body, form="json")
    if answer.status >= 400 or not answer.fields.get(taken):
        raise StepFailed(REFUSED, service=service, detail=refusal(answer, values, "description", "message"))
    return answer.body


def telegram(ctx: StepContext, slot: str, body: dict[str, Any], seconds: Any = 30) -> dict[str, Any]:
    """The message a bot sent, as Telegram gives it."""
    values = ctx.credential(slot)
    url = f"{TELEGRAM_API}/bot{values.get('token', '')}/sendMessage"
    return _send(ctx, values, "Telegram", url, body, seconds, "ok").get("result") or {}


def discord(ctx: StepContext, slot: str, body: dict[str, Any], seconds: Any = 30) -> dict[str, Any]:
    """The message a channel's webhook sent, as Discord gives it (with ?wait=true)."""
    values = ctx.credential(slot)
    address = str(values.get("webhook_url", ""))
    return _send(ctx, values, "Discord", address + ("&" if "?" in address else "?") + "wait=true", body, seconds, "id")


class TelegramSend(NodeType):
    type = "telegramSend"
    section = "telegram"
    label = N_("Telegram: send a message")
    description = N_("Sends a message to a Telegram chat through a bot.")
    group = "action"
    credential_slots = [{"name": "chat", "label": N_("Telegram bot"), "types": ["telegram"]}]
    params = [
        {"name": "chat_id", "label": N_("Chat ID"), "kind": "text", "default": "", "required": True,
         "hint": N_("A chat's or channel's number (a group's starts with -100), or @channelname.")},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "required": True, "lines": 4},
        {"name": "format", "label": N_("Formatting"), "kind": "choice", "choices": ["none", "markdown", "markdown_old", "html"],
         "choice_labels": {"none": N_("Plain text"), "markdown": N_("Markdown"), "markdown_old": N_("Markdown, the older one"),
                           "html": N_("HTML")}, "default": "none",
         "hint": N_("A value from an item goes into HTML as it is: put a stranger's through the filter e.")},
        {"name": "silent", "label": N_("Without a sound"), "kind": "switch", "default": False},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 30},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        text = as_text(ctx.param("text", index))
        chat = ctx.text("chat_id", index)
        if not text.strip():
            raise StepFailed(NO_TEXT)
        if not chat:
            raise StepFailed(NO_CHAT)
        body: dict[str, Any] = {"chat_id": chat, "text": text}
        parse_mode = FORMATS.get(str(ctx.param("format", index) or ""))
        if parse_mode:
            body["parse_mode"] = parse_mode
        if ctx.param("silent", index):
            body["disable_notification"] = True
        sent = telegram(ctx, "chat", body, ctx.param("timeout_seconds", index))
        return {"main": [{**item, "json": {**item.get("json", {}),
                                           "telegram": {"message_id": sent.get("message_id"), "chat_id": chat}}}]}


class DiscordSend(NodeType):
    type = "discordSend"
    section = "discord"
    label = N_("Discord: send a message")
    description = N_("Sends a message to a Discord channel through its webhook.")
    group = "action"
    credential_slots = [{"name": "chat", "label": N_("Discord webhook"), "types": ["discord"]}]
    params = [
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "required": True, "lines": 4},
        {"name": "username", "label": N_("Sender's name"), "kind": "text", "default": "",
         "hint": N_("Empty: the webhook's own name.")},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 30},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        text = as_text(ctx.param("text", index))
        if not text.strip():
            raise StepFailed(NO_TEXT)
        body: dict[str, Any] = {"content": text}
        if username := ctx.text("username", index):
            body["username"] = username
        sent = discord(ctx, "chat", body, ctx.param("timeout_seconds", index))
        return {"main": [{**item, "json": {**item.get("json", {}), "discord": {"message_id": sent.get("id")}}}]}


STEPS: tuple[type[NodeType], ...] = (TelegramSend, DiscordSend)
