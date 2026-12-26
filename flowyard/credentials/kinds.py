# SPDX-License-Identifier: AGPL-3.0-or-later
"""The kinds of credentials: what each holds, in the order its form asks for it, where its values go, which of them are
secrets, and whether what somebody typed fits. The forms (web/credential_form.py), the service that keeps them, the runs
that use them and the vaults that hold them read it here."""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Any

from ..i18n_keys import N_
from ..net import smtp
from ..net.hosts import ascii_host, is_web_address
from ..projects import FieldProblem
from ..whole_numbers import whole

FIELDS = {"header": ("name", "value"), "bearer": ("token",), "basic": ("user", "password"), "query": ("name", "value"),
          "secret": ("secret",),
          # services (plan 22): the host is one of their values, where they go
          "smtp": ("host", "port", "security", "user", "password", "from"),
          "ftp": ("host", "port", "security", "user", "password"),
          "ssh": ("host", "port", "user", "password", "private_key", "host_key"),
          "smb": ("host", "port", "share", "domain", "user", "password"),
          "postgres": ("host", "port", "database", "user", "password", "ssl"),
          "mysql": ("host", "port", "database", "user", "password", "ssl"),
          "imap": ("host", "port", "security", "user", "password"),  # the email trigger (plan 23)
          # chats (the owner, 3. 12.): a bot's token; a channel's webhook address (itself a secret)
          "telegram": ("token",), "discord": ("webhook_url",), "discord_bot": ("token",),  # reads a channel (plan 36)
          # Akamai's API client (plan 37), as its .edgerc gives it: the values go only to its host
          "akamai": ("host", "client_token", "client_secret", "access_token"),
          "jira_cloud": ("site", "email", "api_token"), "jira_dc": ("address", "token"),  # Jira's (plan 70)
          # ntfy (plan 30): its server (empty: https://ntfy.sh), the topic, a token for a server that wants one
          "ntfy": ("server", "topic", "token"),
          # the step AI (plan 32): a provider's API key; a gateway's address (LiteLLM, Bifrost) and its key, if any
          "anthropic": ("api_key",), "openai": ("api_key",), "gemini": ("api_key",),
          "ai_gateway": ("base_url", "api_key"),
          # a generic OAuth2 client (plan 45): its token goes to the hosts listed, as a bearer token's
          "oauth2": ("grant", "authorization_url", "token_url", "client_id", "client_secret", "scope")}
# The values that are secrets, never the name of a header or a user: hidden in what a run keeps, typed hidden in a form,
# taken from a vault
SECRET_FIELDS = ("token", "password", "value", "secret", "private_key", "webhook_url", "api_key", "client_secret",
                 "access_token", "client_token", "api_token")
# The kinds sent to a list of hosts (a service's host is a value): without one their values go nowhere (30. 11.)
HOST_KINDS = ("header", "bearer", "basic", "query", "oauth2")
SERVICE_KINDS = frozenset({"smtp", "ftp", "ssh", "smb", "postgres", "mysql", "imap"})
JIRA_ADDRESS = {"jira_cloud": "site", "jira_dc": "address"}  # the value that says where Jira is (plan 70)
# The hosts a chat's values go to: the service's own, never a list of the credential (the owner, 3. 12.)
FIXED_HOSTS = {"telegram": ["api.telegram.org"], "discord": ["discord.com", "discordapp.com"],
               "discord_bot": ["discord.com", "discordapp.com"],  # plan 36
               # the step AI (plan 32): a provider's key goes to the provider only
               "anthropic": ["api.anthropic.com"], "openai": ["api.openai.com"],
               "gemini": ["generativelanguage.googleapis.com"]}
NTFY_SERVER = "https://ntfy.sh"  # an ntfy credential without a server (plan 30)
# Values a kind may leave empty (a port: the service's own), and the choices of some fields with their default.
# (FTP without a user signs in as anonymous)
OPTIONAL = {"smtp": {"port", "user", "password"}, "ftp": {"port", "user", "password"},
            "ssh": {"port", "password", "private_key", "host_key"},
            "smb": {"port", "domain"}, "postgres": {"port", "password"}, "mysql": {"port", "password"}, "imap": {"port"},
            "ntfy": {"server", "token"}, "ai_gateway": {"api_key"},
            "oauth2": {"authorization_url", "scope"}}  # no authorization address for client credentials
CHOICES = {("smtp", "security"): ("starttls", "tls", "none"), ("ftp", "security"): ("none", "tls"),
           ("imap", "security"): ("tls", "starttls", "none"),
           # TLS in each database's own words: when the server offers it, always unchecked, always checked, never
           ("postgres", "ssl"): ("prefer", "require", "verify-full", "disable"),
           ("mysql", "ssl"): ("preferred", "required", "verify_identity", "disabled"),
           ("oauth2", "grant"): ("authorization_code", "client_credentials")}
UNTRIMMED = ("password", "private_key", "secret", "token", "value", "api_token")  # as typed; an API key has no spaces
MAX_VALUE = 10_000

REQUIRED = N_("Fill this in.")
VALUE_TOO_LONG = N_("A value has at most 10 000 characters.")
BAD_CHOICE = N_("This value does not fit here.")
BAD_PORT = N_("A port is a number from 1 to 65535.")
BAD_HOST = N_("A host is a name such as db.example.com or an address such as 10.0.0.5.")
SSH_NEEDS_A_SECRET = N_("A password or a private key.")
NOT_ITS_FIELD = N_("A credential of this kind has no such value.")
# A value as its service gives it (the owner, 3. 12.; plan 30): a wrong one is said at its field. A Telegram bot's token
# from @BotFather, a Discord channel's webhook address (never an address elsewhere), an ntfy server and topic...
_SERVER = r"https?://[A-Za-z0-9.-]+(:\d{1,5})?"
AS_GIVEN = {("telegram", "token"): (r"\d{3,20}:[A-Za-z0-9_-]{20,100}",
                                    N_("A bot's token as @BotFather gives it, such as 123456:ABC-def.")),
            ("discord", "webhook_url"): (r"https://(discord|discordapp)\.com/api/webhooks/\d+/[A-Za-z0-9_-]+",
                                         N_("A webhook address of Discord, https://discord.com/api/webhooks/…")),
            ("ntfy", "server"): (_SERVER + "/?", N_("An address such as https://ntfy.sh, without a path.")),
            ("ntfy", "topic"): (r"[A-Za-z0-9_-]{1,64}", N_("Letters, digits, - and _, at most 64.")),
            ("ai_gateway", "base_url"): (_SERVER + "(/[A-Za-z0-9._~/-]*)?",
                                         N_("An address such as https://litellm.example.com/v1.")),
            ("akamai", "host"): (r"[a-z0-9-]+(\.[a-z0-9-]+)*\.akamaiapis\.net",
                                 N_("Akamai's API host, such as akab-….luna.akamaiapis.net.")),
            ("jira_cloud", "site"): (r"https://[a-z0-9][a-z0-9-]*\.atlassian\.net/?",
                                     N_("Your Jira Cloud site, such as https://acme.atlassian.net.")),
            ("jira_dc", "address"): (_SERVER + "(/[A-Za-z0-9._~/-]*)?",
                                     N_("Jira's address with its context path, if any, such as "
                                        "https://jira.example.com/jira.")),
            **{("oauth2", name): (r"https?://\S+", N_("Enter an address that starts with https:// or http://."))
               for name in ("authorization_url", "token_url")}}


class _Sign(str):
    """What stands in a form's values for one that was not typed there; never a value itself."""


CLEAR = _Sign("\x00remove")  # a value to remove on edit (review of plan 22): left empty, a field keeps its value
KEPT = _Sign("\x00as it is")  # it stays as it is where it is kept, not read for the form
REFERENCED = _Sign("\x00a secret of the vault")  # chosen from a vault


def service_host(text: str) -> str | None:
    """A service's host as it is kept (review of plan 22): an IP address (IPv6 without brackets) or a name (in
    ASCII, lower case; an underscore as Windows names have); None when it is neither (a port, a path, a scheme)."""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        pass
    return ascii_host(text)


def typed(given: Mapping[str, Any] | None, kind: str) -> bool:
    """Whether a form changes a value of the kind: one typed or chosen, or one to remove. A choice alone, which a list
    always sends, is none."""
    return any(isinstance(value, str) and value and (kind, name) not in CHOICES for name, value in (given or {}).items())


def _one(kind: str, name: str, given: Any, field: str, problems: list[FieldProblem]) -> str:
    """A value as typed, made what is kept, with what is wrong with it said at its field."""
    if isinstance(given, _Sign):
        return given
    pattern, wrong = AS_GIVEN.get((kind, name), (None, ""))
    value = given if isinstance(given, str) else ""
    if name not in UNTRIMMED or pattern:  # a token copied with a stray space or line at times (review of 3. 12., 11)
        value = value.strip()
    if len(value) > MAX_VALUE:
        problems.append(FieldProblem(field, VALUE_TOO_LONG))
    elif not value:
        pass
    elif (kind, name) in CHOICES:
        value = value.lower()
        if value not in CHOICES[(kind, name)]:
            problems.append(FieldProblem(field, BAD_CHOICE))
    elif name == "host" and kind in SERVICE_KINDS:
        host = service_host(value)
        if host is None:
            problems.append(FieldProblem(field, BAD_HOST))
        value = host or value
    elif name == "port" and whole(value, 1, 65535) is None:
        problems.append(FieldProblem(field, BAD_PORT))
    elif (kind, name) == ("smtp", "from"):
        try:
            smtp.sender(value)
        except smtp.BadAddress:
            problems.append(FieldProblem(field, smtp.ONE_ADDRESS))
    elif pattern and not (re.fullmatch(pattern, value) and (not value.startswith("http") or is_web_address(value))):
        problems.append(FieldProblem(field, wrong))
    return value


def checked(environment: str, kind: str, given: Mapping[str, Any] | None, before: Mapping[str, str] | None,
            problems: list[FieldProblem], *, required: bool) -> dict[str, str]:
    """The values of one environment after a form: what is not empty, by name. A field left empty keeps its value of
    `before`, CLEAR removes it; an environment with a value is whole (`required`: also one without)."""
    given, before = given or {}, before or {}
    for name in [one for one, value in given.items() if value and one not in FIELDS.get(kind, ())]:
        problems.append(FieldProblem(f"{environment}.{name}", NOT_ITS_FIELD))  # a name misspelled in the API's body
    if not (required or typed(given, kind) or before and any(given.values())):
        return dict(before)
    found: dict[str, str] = {}
    for name in FIELDS.get(kind, ()):
        field, choices = f"{environment}.{name}", CHOICES.get((kind, name))
        value = _one(kind, name, given.get(name), field, problems)
        value = "" if value is CLEAR else value or before.get(name, "")
        value = value or (choices[0] if choices else "")
        if value:
            found[name] = value
        elif name not in OPTIONAL.get(kind, ()):
            problems.append(FieldProblem(field, REQUIRED))
    if kind == "ssh" and not (found.get("password") or found.get("private_key")):
        problems.append(FieldProblem(f"{environment}.password", SSH_NEEDS_A_SECRET))
    return found
