# SPDX-License-Identifier: AGPL-3.0-or-later
"""The names of a credential's form, for the Credentials page's form and the editor's window (spec
2026-11-29-flowyard-editor-new-credential-design.md; plan 25): the kinds, their fields in one order, their
hints and choices, the kinds sent to a list of hosts; describe_kinds() gives them to the editor as data, so a
new kind or field shows on both."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .. import i18n
from ..credentials import kinds
from ..i18n_keys import N_
from .base import templates

TYPE_NAMES = {"header": N_("Header"), "bearer": N_("Bearer token"), "basic": N_("Basic auth"),
              "query": N_("Query parameter"), "secret": N_("Secret"),
              "smtp": N_("Email (SMTP)"), "ftp": N_("FTP"), "ssh": N_("SSH and SFTP"), "smb": N_("SMB share"),
              "postgres": N_("PostgreSQL"), "mysql": N_("MySQL or MariaDB"), "imap": N_("Mailbox (IMAP)"),
              "telegram": N_("Telegram bot"), "discord": N_("Discord webhook"), "ntfy": N_("ntfy (phone notifications)"),
              "anthropic": N_("Claude (Anthropic)"), "openai": N_("OpenAI"), "gemini": N_("Gemini (Google)"),
              "ai_gateway": N_("AI gateway (OpenAI-compatible: LiteLLM, Bifrost…)"), "discord_bot": N_("Discord bot"),
              "akamai": N_("Akamai EdgeGrid"), "oauth2": N_("OAuth2"),
              "jira_cloud": N_("Jira Cloud"), "jira_dc": N_("Jira Data Center or Server")}  # plan 70
FIELD_NAMES = {"token": N_("Token"), "user": N_("User"), "password": N_("Password"), "name": N_("Name of it"),
               "value": N_("Value"), "secret": N_("Secret"), "host": N_("Host"), "port": N_("Port"),
               "security": N_("Security"), "from": N_("Sender address"), "private_key": N_("Private key"),
               "host_key": N_("Host key"), "share": N_("Share"), "domain": N_("Domain"), "database": N_("Database"),
               "ssl": N_("SSL"), "webhook_url": N_("Webhook address"), "server": N_("Server"), "topic": N_("Topic"),
               "api_key": N_("API key"), "base_url": N_("Address"), "client_token": N_("Client token"),
               "client_secret": N_("Client secret"), "access_token": N_("Access token"),
               # OAuth2 (plan 45)
               "grant": N_("Grant"), "authorization_url": N_("Authorization address"), "token_url": N_("Token address"),
               "client_id": N_("Client ID"), "scope": N_("Scopes"),
               # Jira (plan 70)
               "site": N_("Site"), "email": N_("Email of the account"), "api_token": N_("API token"),
               "address": N_("Address")}
# What a field of a service takes, under it (plan 22)
FIELD_HINTS = {"port": N_("Empty: the service's own."), "private_key": N_("In PEM, instead of a password."),
               "host_key": N_("The SHA256 fingerprint of the server's ed25519 key (or of the key it offers first), as "
                              "ssh-keygen -l prints it; empty: any key (not safe)."),
               "domain": N_("Empty: none."),
               "webhook_url": N_("In Discord: the channel's settings, Integrations, Webhooks, Copy Webhook URL."),
               "server": N_("Empty: https://ntfy.sh."),
               "topic": N_("The topic the phone's ntfy app follows; on ntfy.sh anybody who knows it reads it: choose one hard to guess."),
               "base_url": N_("The gateway's address with its path, such as https://litellm.example.com/v1; an internal one only when an admin allows it (Settings → Runs)."),
               "authorization_url": N_("Where a person signs in to connect it; empty for Client credentials."),
               "token_url": N_("Where Flowyard gets and renews the tokens."),
               "scope": N_("As the provider writes them, separated by spaces; empty: the provider's own."),
               "site": N_("Such as https://acme.atlassian.net."),
               "api_token": N_("Made at id.atlassian.com: Security, API tokens. "
                               "Jira acts as the account it belongs to."),
               "address": N_("Jira's address with its context path, if any, such as https://jira.example.com/jira. "
                             "The token: a personal access token (your profile in Jira, Personal Access Tokens).")}
# The words for one kind alone, of a field that many have
KIND_HINTS = {("telegram", "token"): N_("As @BotFather gives it; the bot's ID is a part of it. The chat is given in the step: "
                                        "one bot can write to many.")}
# The choices of a field, chosen from a list (review of plan 22), in each kind's own words
UNENCRYPTED = N_("None: not encrypted")
OFFERED = N_("When the server offers it, its certificate not checked")
UNCHECKED = N_("Always, its certificate not checked")
CHECKED = N_("Always, its certificate and name checked")
CHOICE_NAMES = {("smtp", "security"): {"starttls": N_("STARTTLS, usually port 587"),
                                       "tls": N_("TLS from the start, usually port 465"), "none": UNENCRYPTED},
                ("ftp", "security"): {"none": UNENCRYPTED, "tls": N_("TLS (explicit FTPS)")},
                ("imap", "security"): {"tls": N_("TLS from the start, usually port 993"),
                                       "starttls": N_("STARTTLS, usually port 143"), "none": UNENCRYPTED},
                ("postgres", "ssl"): {"prefer": OFFERED, "require": UNCHECKED, "verify-full": CHECKED, "disable": UNENCRYPTED},
                ("mysql", "ssl"): {"preferred": OFFERED, "required": UNCHECKED, "verify_identity": CHECKED,
                                   "disabled": UNENCRYPTED},
                ("oauth2", "grant"): {"authorization_code": N_("Authorization code: a person connects it"),
                                      "client_credentials": N_("Client credentials: machine to machine")}}
AS_IT_IS = N_("As it is")
# the kinds sent to a list of hosts (a service's host is a value); a secret's are optional, for HTTP Request (plan 80)
HOSTS_OF = (*kinds.HOST_KINDS, "secret")
# The fields of all kinds in one order that keeps each kind's own (the host first, the password before a key)
VALUE_FIELDS = ("grant", "authorization_url", "token_url", "client_id",  # OAuth2's (plan 45), its secret below
                "host", "port", "security", "database", "share", "domain", "server", "topic", "base_url", "name", "value",
                "site", "email", "address",  # Jira's (plan 70)
                "token", "api_key", "api_token", "client_token", "client_secret", "access_token",  # Akamai's (plan 37)
                "user", "password",
                "private_key", "host_key", "secret", "from", "ssl", "webhook_url", "scope")


def hint_of(kind: str, name: str) -> str | None:
    said = KIND_HINTS.get((kind, name)) or FIELD_HINTS.get(name)
    return i18n.translate(said) if said else None


def choice_list(kind: str, name: str) -> list[tuple[str, str]]:
    return [(value, i18n.translate(CHOICE_NAMES[(kind, name)][value])) for value in kinds.CHOICES[(kind, name)]]


# The values typed hidden, on the page (_credential_values.html reads it) and in the editor's window (review of
# plan 25, M8); a private key has lines
PASSWORD_FIELDS = tuple(name for name in kinds.SECRET_FIELDS if name != "private_key")
templates.env.globals["password_fields"] = PASSWORD_FIELDS


def _input(kind: str, name: str) -> str:
    if (kind, name) in kinds.CHOICES:
        return "choice"
    if name == "private_key":
        return "lines"
    return "password" if name in PASSWORD_FIELDS else "text"


def describe_kinds(types: Iterable[str]) -> list[dict[str, Any]]:
    """The kinds of `types` Flowyard knows, in its order, each with its fields as the form draws them, in the
    request's language."""
    wanted = set(types)
    return [{"kind": kind, "label": i18n.translate(label), "hosts": kind in HOSTS_OF,
             "fields": [{"name": name, "label": i18n.translate(FIELD_NAMES[name]), "input": _input(kind, name),
                         "choices": [list(one) for one in choice_list(kind, name)] if (kind, name) in kinds.CHOICES
                         else None,
                         "hint": hint_of(kind, name),
                         "referable": name in kinds.SECRET_FIELDS}
                        for name in VALUE_FIELDS if name in kinds.FIELDS[kind]]}
            for kind, label in TYPE_NAMES.items() if kind in wanted]
