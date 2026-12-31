# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notify (plan 30; the owner, 3. 12.): one message each time the step runs, to the channels ticked: e-mail,
Telegram, Discord and ntfy, each through a credential of its own; never the instance's mail server (Settings → Email),
which is the instance's own, for invitations and passwords (the owner, 3. 12.). The title and text
take the run's data of the first item. A channel that fails leaves the others; the step fails naming it, unless told
to go on. The items go on with what was sent where; never a secret in what it says."""
from __future__ import annotations

from typing import Any

from ...credentials.kinds import NTFY_SERVER
from ...credentials.runtime import secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ..base import NodeType, StepContext
from ..values import text as as_text
from . import FAILED, chat, refusal
from .email import NO_RECIPIENT, addresses, deliver, letter

CHANNELS = ["email", "telegram", "discord", "ntfy"]
PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "max": 5}
PRIORITY_NAMES = {"min": N_("Lowest"), "low": N_("Low"), "default": N_("Normal"), "high": N_("High"), "max": N_("Highest")}
NO_CHANNEL = N_("Tick a channel.")
NO_TEXT = N_("Fill in the text.")
NO_MAIL_ACCOUNT = N_("Choose an email account.")
DID_NOT_TAKE = N_("{channel} did not take the message: {why_said}")
NOT_EVERY_CHANNEL = N_("Not every channel took the message: {detail}")
NAMES = {"email": "Email", "telegram": "Telegram", "discord": "Discord", "ntfy": "ntfy"}


def _email(ctx: StepContext, title: str, text: str) -> str | None:
    """The addresses the server refused while it took the others (review M5), or None."""
    to = addresses(ctx.param("email_to", 0))
    if not to:
        raise StepFailed(NO_RECIPIENT)
    if (ctx.node.get("credentials") or {}).get("smtp") is None:
        raise StepFailed(NO_MAIL_ACCOUNT)
    values = ctx.credential("smtp")
    refused = ", ".join(deliver(ctx, values, letter(ctx, values, to, title, text), to))
    return ctx.run.hide(cut(refused, 300)) or None


def _telegram(ctx: StepContext, title: str, text: str) -> None:
    chat.telegram(ctx, "telegram", {"chat_id": ctx.text("chat_id"), "text": f"{title}\n\n{text}" if title else text})


def _discord(ctx: StepContext, title: str, text: str) -> None:
    chat.discord(ctx, "discord", {"content": f"**{title}**\n{text}" if title else text})


def _ntfy(ctx: StepContext, title: str, text: str) -> None:
    """JSON to the server's root: a title in any language (a header would not carry it)."""
    values = ctx.credential("ntfy")
    token = str(values.get("token") or "")
    body: dict[str, Any] = {"topic": values.get("topic"), "title": title, "message": text,
                            "priority": PRIORITIES.get(str(ctx.param("priority", 0) or "default"), 3)}
    answer = ctx.call("POST", str(values.get("server") or NTFY_SERVER).rstrip("/") + "/", seconds=30,
                      hidden=secrets_of(values), headers=[("Authorization", f"Bearer {token}")] if token else [],
                      json_body=body, form="json", secret_headers=("Authorization",))
    if answer.status >= 400 or not answer.fields.get("id"):
        raise StepFailed(chat.REFUSED, service="ntfy", detail=refusal(answer, values, "error"))


SENDERS = {"email": _email, "telegram": _telegram, "discord": _discord, "ntfy": _ntfy}


class Notify(NodeType):
    type = "notify"
    label = N_("Notify")
    description = N_("Sends one message to the channels you tick: email, Telegram, Discord or ntfy.")
    group = "action"
    # each shown only while its channel is ticked (the owner, 4. 12.), as the fields of the channels
    credential_slots = [
        {"name": "smtp", "label": N_("Email account"), "types": ["smtp"], "shown_when": {"channels": ["email"]}},
        {"name": "telegram", "label": N_("Telegram bot"), "types": ["telegram"], "shown_when": {"channels": ["telegram"]}},
        {"name": "discord", "label": N_("Discord webhook"), "types": ["discord"], "shown_when": {"channels": ["discord"]}},
        {"name": "ntfy", "label": N_("ntfy"), "types": ["ntfy"], "shown_when": {"channels": ["ntfy"]}},
    ]
    params = [
        {"name": "channels", "label": N_("Channels"), "kind": "choices", "choices": list(CHANNELS),
         "choice_labels": {"email": N_("Email"), "telegram": N_("Telegram"), "discord": N_("Discord"),
                           "ntfy": N_("ntfy (phone notifications)")}, "default": "email"},
        {"name": "title", "label": N_("Title"), "kind": "text", "default": ""},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "required": True, "lines": 4,
         "hint": N_("{{ }} takes the run's data of the first item.")},
        {"name": "email_to", "label": N_("Email to"), "kind": "text", "default": "",
         "shown_when": {"channels": ["email"]}, "hint": N_("Addresses separated by commas.")},
        {"name": "chat_id", "label": N_("Chat ID"), "kind": "text", "default": "", "shown_when": {"channels": ["telegram"]}},
        {"name": "priority", "label": N_("Priority in ntfy"), "kind": "choice", "choices": list(PRIORITIES),
         "choice_labels": PRIORITY_NAMES, "default": "default", "shown_when": {"channels": ["ntfy"]}},
        {"name": "go_on", "label": N_("Go on when a channel fails"), "kind": "switch", "default": False},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        ticked, title, text = message(ctx)
        said, failed = send(ctx, ticked, title, text)
        if failed and not ctx.param("go_on", 0):
            raise not_sent(failed)
        return {"main": [{**item, "json": {**item.get("json", {}), "notify": said}} for item in ctx.items]}


def message(ctx: StepContext) -> tuple[list[str], str, str]:
    """The channels ticked, the title and the text of the message (Notify's, and Approval's and Form's)."""
    ticked = [one.strip() for one in str(ctx.param("channels", 0) or "").split(",") if one.strip() in SENDERS]
    if not ticked:
        raise StepFailed(NO_CHANNEL)
    title, text = as_text(ctx.param("title", 0)), as_text(ctx.param("text", 0))
    if not text.strip():
        raise StepFailed(NO_TEXT)
    return ticked, title, text


def send(ctx: StepContext, ticked: list[str], title: str, text: str,
         kept_key: str = "sent") -> tuple[dict[str, str], dict[str, StepFailed]]:
    """Send on each channel ticked: what was said of each, and why those that failed did (never a secret). A Retry sends
    again only where it failed (review I3): the channels that took it are kept in ctx.kept[kept_key] (Approval keeps its
    reminder's apart)."""
    said: dict[str, str] = {}
    failed: dict[str, StepFailed] = {}
    sent = ctx.kept[kept_key] = set(ctx.kept.get(kept_key) or ())  # a list after a resume (plan 35)
    for channel in ticked:
        refused = None
        try:
            if channel not in sent:
                refused = SENDERS[channel](ctx, title, text)
        except StepFailed as why:
            why.values = ctx.run.hide(why.values)  # a sentence is made of them below, and a secret that was cut nobody finds in it
            failed[channel] = why
        except Exception as error:  # noqa: BLE001 - said by its kind only: its words could carry a secret
            failed[channel] = StepFailed(FAILED, detail=type(error).__name__)
        if channel in failed:
            said[channel] = f"failed: {failed[channel].words()}"
        else:
            said[channel] = f"sent; refused: {refused}" if refused else "sent"
            sent.add(channel)
    return said, failed


def lines(failed: dict[str, StepFailed], sentence: str = DID_NOT_TAKE) -> list[dict[str, Any]]:
    """The channels that failed, a line of the step's console (StepContext.log) for each."""
    return [{"message": sentence, "values": {**why.said(), "channel": NAMES[channel]}} for channel, why in failed.items()]


def not_sent(failed: dict[str, StepFailed]) -> StepFailed:
    """What the step says of the channels that failed: of one its own sentence, in the reader's language too."""
    if len(failed) == 1:
        [one] = lines(failed)
        return StepFailed(one["message"], **one["values"])
    return StepFailed(NOT_EVERY_CHANNEL, detail="; ".join(f"{NAMES[channel]}: {why.words()}" for channel, why in failed.items()))


STEPS: tuple[type[NodeType], ...] = (Notify,)
