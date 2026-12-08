# SPDX-License-Identifier: AGPL-3.0-or-later
"""The values of some credential kinds checked as their service gives them (the owner, 3. 12.; plan 30): a
Telegram bot's token, a Discord webhook's address, an ntfy server and topic. A wrong one is said at its field."""
from __future__ import annotations

import re

from ..i18n_keys import N_

# A chat's value as the service gives it (the owner, 3. 12.): a Telegram bot's token from @BotFather, a Discord
# channel's webhook address (Server settings → Integrations → Webhooks): never an address elsewhere.
CHECKED = {("telegram", "token"): N_("A bot's token as @BotFather gives it, such as 123456:ABC-def."),
           ("discord", "webhook_url"): N_("A webhook address of Discord, https://discord.com/api/webhooks/…"),
           ("ntfy", "server"): N_("An address such as https://ntfy.sh, without a path."),
           ("ntfy", "topic"): N_("Letters, digits, - and _, at most 64."),
           ("ai_gateway", "base_url"): N_("An address such as https://litellm.example.com/v1."),
           ("akamai", "host"): N_("Akamai's API host, such as akab-….luna.akamaiapis.net."),
           ("jira_cloud", "site"): N_("Your Jira Cloud site, such as https://acme.atlassian.net."),
           ("jira_dc", "address"): N_("Jira's address with its context path, if any, such as "
                                      "https://jira.example.com/jira.")}
_PATTERNS = {("telegram", "token"): re.compile(r"\d{3,20}:[A-Za-z0-9_-]{20,100}"),
             ("discord", "webhook_url"): re.compile(r"https://(discord|discordapp)\.com/api/webhooks/\d+/[A-Za-z0-9_-]+"),
             ("ntfy", "server"): re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?/?"),
             ("ntfy", "topic"): re.compile(r"[A-Za-z0-9_-]{1,64}"),
             ("ai_gateway", "base_url"): re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?"),
             ("akamai", "host"): re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.akamaiapis\.net"),
             ("jira_cloud", "site"): re.compile(r"https://[a-z0-9][a-z0-9-]*\.atlassian\.net/?"),
             ("jira_dc", "address"): re.compile(r"https?://[A-Za-z0-9.-]+(:\d{1,5})?(/[A-Za-z0-9._~/-]*)?")}


def fits(kind: str, name: str, value: str) -> bool:
    pattern = _PATTERNS.get((kind, name))
    return pattern is None or bool(pattern.fullmatch(value))
