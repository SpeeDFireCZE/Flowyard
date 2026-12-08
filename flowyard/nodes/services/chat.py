# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telegram and Discord: send a message (the owner, 3. 12.). Each item sends one message through HTTP Request's
client (its guard and limits) with a credential of the service: a bot's token (Telegram) or a channel's webhook
address (Discord), both secret values that go only to the service's own hosts (credentials.runtime.FIXED_HOSTS).
The service's answer goes on with the item; a refusal is said in the service's words, never with the secret."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ...credentials.runtime import mask
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net import client as http
from ..base import NodeType, StepContext
from ..steps import REQUEST_MESSAGES, _timeout

TELEGRAM_API = "https://api.telegram.org"  # the tests point it at a server of their own
NO_TEXT = N_("Fill in the text.")
NO_CHAT = N_("Fill in the chat ID.")
REFUSED = N_("{service} refused the message: {detail}")
NOT_ITS_HOST = N_("The credential “{name}” goes only to {service}.")
FORMATS = {"markdown": "MarkdownV2", "html": "HTML"}


def _send(ctx: StepContext, index: int, service: str, url: str, body: dict[str, Any], secrets: list[str],
          slot: str = "chat") -> Any:
    """POST `body` to `url` (a host of the credential's own in `slot`), the answer's JSON; StepFailed in words without
    secrets."""
    values = ctx.credential(slot)
    host = (urlsplit(url).hostname or "").lower()
    if host not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_HOST, name=values.name, service=service)
    try:
        answer = http.send("POST", url, params=[], headers=[], json_body=body,
                           timeout=_timeout(ctx.param("timeout_seconds", index), ctx.run.deadline),
                           allowed=ctx.run.allowed_hosts, form="json", to_file=ctx.run.save_file, fail_status=False)
    except http.RequestFailed as failed:
        raise StepFailed(REQUEST_MESSAGES[failed.kind], **mask(failed.values, secrets)) from None
    found = answer.body if isinstance(answer.body, dict) else {}
    if answer.status >= 400 or found.get("ok") is False:
        detail = found.get("description") or found.get("message") or f"HTTP {answer.status}"
        raise StepFailed(REFUSED, service=service, detail=mask(str(detail), secrets)[:500])
    return found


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
        {"name": "format", "label": N_("Formatting"), "kind": "choice", "choices": ["none", "markdown", "html"],
         "choice_labels": {"none": N_("Plain text"), "markdown": N_("Markdown"), "html": N_("HTML")}, "default": "none"},
        {"name": "silent", "label": N_("Without a sound"), "kind": "switch", "default": False},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "default": 30},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        text = str(ctx.param("text", index) or "")
        chat = str(ctx.param("chat_id", index) or "").strip()
        if not text.strip():
            raise StepFailed(NO_TEXT)
        if not chat:
            raise StepFailed(NO_CHAT)
        token = str(ctx.credential("chat").get("token", ""))
        body: dict[str, Any] = {"chat_id": chat, "text": text}
        parse_mode = FORMATS.get(str(ctx.param("format", index) or ""))
        if parse_mode:
            body["parse_mode"] = parse_mode
        if ctx.param("silent", index) in (True, "true"):
            body["disable_notification"] = True
        found = _send(ctx, index, "Telegram", f"{TELEGRAM_API}/bot{token}/sendMessage", body, [token])
        result = found.get("result") or {}
        return {"main": [{**item, "json": {**item.get("json", {}),
                                           "telegram": {"message_id": result.get("message_id"), "chat_id": chat}}}]}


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
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "default": 30},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        text = str(ctx.param("text", index) or "")
        if not text.strip():
            raise StepFailed(NO_TEXT)
        address = str(ctx.credential("chat").get("webhook_url", ""))
        body: dict[str, Any] = {"content": text}
        username = str(ctx.param("username", index) or "").strip()
        if username:
            body["username"] = username
        url = address + ("&" if "?" in address else "?") + "wait=true"  # the answer: the message, with its id
        found = _send(ctx, index, "Discord", url, body, [address])
        return {"main": [{**item, "json": {**item.get("json", {}), "discord": {"message_id": found.get("id")}}}]}


STEPS: tuple[type[NodeType], ...] = (TelegramSend, DiscordSend)
