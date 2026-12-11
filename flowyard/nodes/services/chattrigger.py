# SPDX-License-Identifier: AGPL-3.0-or-later
"""The starts Telegram message and Discord message (plan 36; spec 2026-12-04 chat starts and variables, A; the
owner, 4. 12.: Flowyard asks by itself, no public address). Each message a bot gets is one run with one item; the
reading is flowyard/runs/chats.py's. As Email received: in production while production is on, in UAT only with Run
in UAT too; the first look only remembers where the newest message is."""
from __future__ import annotations

from typing import Any

from ...i18n_keys import N_
from .. import only_when
from ..base import NodeType

UAT_TOO = {"name": "uat_too", "label": N_("Run in UAT too"), "kind": "switch", "default": False,
           "hint": N_("Production runs it always while it is on; UAT only with this.")}


class TelegramTrigger(NodeType):
    type = "telegramTrigger"
    section = "telegram"
    label = N_("Telegram message")
    description = N_("Starts the workflow for each message a Telegram bot gets.")
    group = "trigger"
    inputs = ()
    credential_slots = [{"name": "bot", "label": N_("Telegram bot"), "types": ["telegram"]}]
    params = [
        {"name": "chats", "label": N_("Chats"), "kind": "text", "default": "",
         "hint": N_("Chat IDs separated by commas; empty: any chat the bot is in. Only messages that arrive after "
                    "its first look run.")},
        {"name": "commands_only", "label": N_("Only commands"), "kind": "switch", "default": False,
         "hint": N_("Only messages that start with /, such as /order.")},
        *only_when.params_of("telegramTrigger"),  # plan 76
        UAT_TOO,
    ]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"json": {"text": "", "chat": {"id": 0, "type": "", "title": ""},
                          "from": {"id": 0, "name": "", "username": ""}, "message_id": 0, "date": "",
                          "command": None, "telegram": {}}}]


class DiscordTrigger(NodeType):
    type = "discordTrigger"
    section = "discord"
    label = N_("Discord message")
    description = N_("Starts the workflow for each new message in a Discord channel.")
    group = "trigger"
    inputs = ()
    credential_slots = [{"name": "bot", "label": N_("Discord bot"), "types": ["discord_bot"]}]
    params = [
        {"name": "channel", "load": {}, "label": N_("Channel ID"), "kind": "text", "default": "", "required": True,
         "hint": N_("In Discord with Developer Mode on: the channel's menu, Copy Channel ID. The bot needs the "
                    "Message Content intent (Developer Portal, Bot), else the text comes empty.")},
        {"name": "every", "label": N_("Look every (seconds)"), "kind": "number", "default": 10,
         "hint": N_("5 to 300 seconds.")},
        {"name": "bots_too", "label": N_("Bots too"), "kind": "switch", "default": False,
         "hint": N_("Messages of other bots too; never the bot's own.")},
        *only_when.params_of("discordTrigger"),  # plan 76
        UAT_TOO,
    ]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"json": {"text": "", "channel_id": "", "author": {"id": "", "name": "", "bot": False},
                          "message_id": "", "date": "", "discord": {}}}]


STEPS: tuple[type[NodeType], ...] = (TelegramTrigger, DiscordTrigger)
