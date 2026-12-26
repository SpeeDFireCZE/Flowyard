# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text channels of the servers a Discord bot is in (plan 67), as "Server / #channel", for Discord message."""
from __future__ import annotations

import time
from typing import Any

from ..engine import StepFailed
from ..nodes.values import as_list
from ..runs import chats
from . import Cut, loader
from .fetch import get_json

MAX_SERVERS = 100
TEXT = (0, 5)  # Discord's text and announcement channels


@loader("discordTrigger", "channel")
def channels(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    """Within `timeout` in all (a call each server): what was listed by then; a server it may not read (429, 403) is
    skipped, not the whole list (review of plans 64-67)."""
    end = time.monotonic() + timeout
    headers = [("Authorization", f"Bot {values.get('token') or ''}")]
    servers = as_list(get_json(f"{chats.DISCORD_API}/api/v10/users/@me/guilds", values, allowed, timeout, "Discord", headers))
    made: list[dict[str, str]] = []
    for number, server in enumerate(servers):
        left = end - time.monotonic()
        if left <= 0 or number >= MAX_SERVERS:
            return Cut(made)
        if not isinstance(server, dict) or not str(server.get("id", "")).isdigit():
            continue
        try:
            found = get_json(f"{chats.DISCORD_API}/api/v10/guilds/{server['id']}/channels", values, allowed,
                             max(1.0, left), "Discord", headers)
        except StepFailed:
            continue
        made += [{"value": str(one["id"]), "label": f"{server.get('name') or server['id']} / #{one.get('name') or ''}"}
                 for one in as_list(found) if isinstance(one, dict) and one.get("type") in TEXT and one.get("id")]
    return made
