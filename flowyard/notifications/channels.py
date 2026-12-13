# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the instance's notifications go (plan 31, Task 3; the owner, 4. 12.: for the whole instance): Settings →
Notifications sets e-mail (addresses, through the instance's mail server of Settings → Email: these are the
instance's own messages), Telegram (a bot's token and a chat ID), Discord (a webhook) and ntfy (a server, a topic, an
optional token, a priority). Each on or off, with Send a test. The secrets are kept encrypted (instance_settings'
secrets) and never shown again; a secret field left empty keeps the stored one. The admin's channels may be internal
addresses: the admin is trusted, the workflows' guard of internal hosts does not apply."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from .. import audit, instance_settings, mail
from ..i18n import translate
from ..i18n_keys import N_
from ..models import Setting
from ..net import client as http
from ..nodes.services import chat
from ..secret_box import SecretBox, SecretBoxError

log = logging.getLogger("flowyard.notifications")

CHANNELS = ("email", "telegram", "discord", "ntfy")
FIELDS: dict[str, tuple[str, ...]] = {"email": ("to",), "telegram": ("token", "chat_id"),
                                      "discord": ("webhook_url",), "ntfy": ("server", "topic", "token", "priority")}
SECRETS = {("telegram", "token"), ("discord", "webhook_url"), ("ntfy", "token")}
PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "max": 5}
NTFY_SERVER = "https://ntfy.sh"
TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")
ANYWHERE = ["0.0.0.0/0", "::/0"]  # the admin's own addresses (see the module)
TIMEOUT = 20.0
TELEGRAM_MAX, DISCORD_MAX = 4096, 2000  # the longest message each takes

BAD_ADDRESSES = N_("Enter e-mail addresses separated by commas.")
NEEDED = N_("Fill this in.")
BAD_URL = N_("Enter an address that starts with https:// or http://.")
BAD_TOPIC = N_("A topic is letters, digits, - and _ (at most 64).")
BAD_PRIORITY = N_("Choose a priority.")
REFUSED = N_("{service} refused the message: {detail}")
NO_MAIL_SERVER = N_("Settings → Email has no mail server.")
STORED_SECRET_LOST = N_("A stored secret cannot be read with this encryption key: enter it again.")
TEST_TITLE = N_("A test of Flowyard's notifications")
TEST_TEXT = N_("If you read this, notifications reach you here.")


class ChannelsInvalid(Exception):
    def __init__(self, problems: dict[str, tuple[str, dict[str, Any]]]) -> None:
        super().__init__(", ".join(problems))
        self.problems = problems


class ChannelFailed(Exception):
    """A channel did not take the message: an English text key and its values, never a secret."""

    def __init__(self, key: str, values: dict[str, Any] | None = None) -> None:
        self.key, self.values = key, values or {}
        super().__init__(key.format(**self.values))


def _key(channel: str, field: str) -> str:
    return f"notifications.{channel}.{field}"


def _kept(db: Session, channel: str, field: str) -> bool:
    """Whether a value is stored (a secret's too, without reading it)."""
    return db.get(Setting, _key(channel, field)) is not None


def view(db: Session) -> dict[str, dict[str, Any]]:
    """What the page shows: each channel on or off, its plain values, and whether each secret is set."""
    shown: dict[str, dict[str, Any]] = {}
    for channel in CHANNELS:
        one: dict[str, Any] = {"on": instance_settings.get(db, _key(channel, "on")) == "1"}
        for field in FIELDS[channel]:
            if (channel, field) in SECRETS:
                one[f"{field}_set"] = _kept(db, channel, field)
            else:
                one[field] = instance_settings.get(db, _key(channel, field)) or ""
        shown[channel] = one
    return shown


def _addresses(text: str) -> list[str] | None:
    parts = [part.strip() for part in re.split(r"[,\n]", text or "") if part.strip()]
    found = [mail._one_address(part) for part in parts]
    return None if not parts or any(one is None for one in found) else [one.addr_spec for one in found if one]


def _url(text: str) -> bool:
    parts = urlsplit(text or "")
    return parts.scheme in ("http", "https") and bool(parts.hostname) and len(text) <= 2000


def _problems(channel: str, values: dict[str, str], stored: dict[str, bool]) -> dict[str, tuple[str, dict]]:
    """What does not hold, by field; a channel switched off is only kept, never checked."""
    if values.get("on") != "1":
        return {}
    problems: dict[str, tuple[str, dict]] = {}
    if channel == "email" and _addresses(values.get("to", "")) is None:
        problems["to"] = (BAD_ADDRESSES, {})
    if channel == "telegram":
        if not values.get("token") and not stored.get("token"):
            problems["token"] = (NEEDED, {})
        if not 0 < len(values.get("chat_id", "").strip()) <= 64:
            problems["chat_id"] = (NEEDED, {})
    if channel == "discord" and not (_url(values.get("webhook_url", "")) or
                                     (not values.get("webhook_url") and stored.get("webhook_url"))):
        problems["webhook_url"] = (BAD_URL, {})
    if channel == "ntfy":
        if values.get("server") and not _url(values["server"]):
            problems["server"] = (BAD_URL, {})
        if not TOPIC.fullmatch(values.get("topic", "").strip()):
            problems["topic"] = (BAD_TOPIC, {})
        if values.get("priority", "default") not in PRIORITIES:
            problems["priority"] = (BAD_PRIORITY, {})
    return problems


def save(db: Session, box: SecretBox, channel: str, values: dict[str, str], *, actor: Any, ip: str | None) -> None:
    """A channel's values (the admins of the instance; the route checks); ChannelsInvalid by field."""
    stored = {field: _kept(db, channel, field) for field in FIELDS[channel]}
    values = {key: str(value or "").strip() for key, value in values.items()}
    problems = _problems(channel, values, stored)
    # ntfy's kept token is for the server it was entered for, switched on or off (security audit of 12. 12.); another
    # server takes a token typed, or none with Forget the stored token (code review: it could not be taken away)
    forget = channel == "ntfy" and values.get("forget_token") == "1" and not values.get("token")
    if channel == "ntfy" and stored.get("token") and not values.get("token") and not forget \
            and values.get("server", "") != (instance_settings.get(db, _key("ntfy", "server")) or ""):
        problems["token"] = (instance_settings.SECRET_AGAIN, {})
    if problems:
        raise ChannelsInvalid(problems)
    instance_settings.set(db, _key(channel, "on"), "1" if values.get("on") == "1" else "0")
    for field in FIELDS[channel]:
        value = values.get(field, "")
        if (channel, field) in SECRETS:
            if value:
                instance_settings.set_secret(db, _key(channel, field), value, box)
            elif forget and field == "token":
                instance_settings.remove(db, _key(channel, field))
        else:
            if field == "to":  # as typed when it is no list of addresses (a channel switched off; review M16)
                value = ", ".join(_addresses(value) or []) or value
            instance_settings.set(db, _key(channel, field), value)
    audit.record(db, "notifications.channel_saved", actor=actor, ip=ip,
                 details={"channel": channel, "on": values.get("on") == "1"})


def _secret(db: Session, box: SecretBox, channel: str, field: str) -> str:
    try:
        return instance_settings.get_secret(db, _key(channel, field), box) or ""
    except SecretBoxError:
        raise ChannelFailed(STORED_SECRET_LOST) from None


def _post(service: str, url: str, body: dict[str, Any], secrets: list[str],
          headers: Sequence[tuple[str, str]] = ()) -> None:
    def hidden(text: str) -> str:
        for secret in secrets:
            if secret:
                text = text.replace(secret, "••••")
        return text

    def no_file(*_args: Any) -> Any:
        raise ChannelFailed(REFUSED, {"service": service, "detail": "a file instead of an answer"})

    try:
        answer = http.send("POST", url, params=[], headers=list(headers), json_body=body, timeout=TIMEOUT,
                           allowed=ANYWHERE, form="json", to_file=no_file,
                           secret_headers=("Authorization",) if headers else ())
    except http.RequestFailed as failed:
        raise ChannelFailed(REFUSED, {"service": service, "detail": hidden(str(failed.kind))}) from None
    if answer.status >= 400:
        raise ChannelFailed(REFUSED, {"service": service, "detail": f"HTTP {answer.status}"})


def _email(found: Any, password: str | None, addresses: list[str], title: str, text: str) -> None:
    """Every address gets it, whichever fails (review M11); the failures said together."""
    failed = []
    for address in addresses:
        try:
            mail.send_prepared(found, password, address, title, text, tell=False)
        except mail.MailFailed as error:
            failed.append(str(error)[:200])
    if failed:
        raise ChannelFailed(REFUSED, {"service": "E-mail", "detail": "; ".join(failed)[:300]})


def _delivery(db: Session, box: SecretBox, channel: str, title: str, text: str) -> Callable[[], None]:
    """What sends the message, with everything read from the database first: no session is held while it sends
    (review M11)."""
    if channel == "email":
        stored = instance_settings.get(db, _key("email", "to")) or ""
        try:
            found, password = mail.prepare(db, box, tell=False)
        except mail.NotConfigured:
            raise ChannelFailed(NO_MAIL_SERVER) from None
        except mail.MailFailed as failed:
            raise ChannelFailed(REFUSED, {"service": "E-mail", "detail": str(failed)[:300]}) from None
        addresses = [one.strip() for one in stored.split(",") if one.strip()]
        return lambda: _email(found, password, addresses, title, text)
    if channel == "telegram":
        token = _secret(db, box, "telegram", "token")
        body = {"chat_id": instance_settings.get(db, _key("telegram", "chat_id")),
                "text": (f"{title}\n\n{text}" if title else text)[:TELEGRAM_MAX]}
        return lambda: _post("Telegram", f"{chat.TELEGRAM_API}/bot{token}/sendMessage", body, [token])
    if channel == "discord":
        address = _secret(db, box, "discord", "webhook_url")
        # at most Discord's length, and no @everyone a workflow's name could bring in (review M12)
        body = {"content": (f"**{title}**\n{text}" if title else text)[:DISCORD_MAX], "allowed_mentions": {"parse": []}}
        return lambda: _post("Discord", address, body, [address])
    token = _secret(db, box, "ntfy", "token")
    server = (instance_settings.get(db, _key("ntfy", "server")) or NTFY_SERVER).rstrip("/")
    priority = instance_settings.get(db, _key("ntfy", "priority")) or "default"
    body = {"topic": instance_settings.get(db, _key("ntfy", "topic")), "title": title, "message": text,
            "priority": PRIORITIES.get(priority, 3)}
    headers = [("Authorization", f"Bearer {token}")] if token else []
    return lambda: _post("ntfy", server + "/", body, [token], headers)


def send(db: Session, box: SecretBox, channel: str, title: str, text: str) -> None:
    """One message on one channel; ChannelFailed in words without a secret."""
    _delivery(db, box, channel, title, text)()


def send_all(database: Any, box: SecretBox, title: str, text: str) -> dict[str, str]:
    """The message on every channel that is on: {channel: "sent" or what went wrong}; one failing leaves the
    others, and is logged."""
    said: dict[str, str] = {}
    for channel in CHANNELS:
        try:
            with database.session() as db:
                if instance_settings.get(db, _key(channel, "on")) != "1":
                    continue
                deliver = _delivery(db, box, channel, title, text)
            deliver()
            said[channel] = "sent"
        except ChannelFailed as failed:
            said[channel] = str(failed)
            log.warning("a notification did not go out by %s: %s", channel, failed)
        except Exception as error:  # noqa: BLE001 - said by its kind only: its words could carry a secret
            said[channel] = type(error).__name__
            log.warning("a notification did not go out by %s: %s", channel, type(error).__name__)
    return said


def send_test(db: Session, box: SecretBox, channel: str, *, actor: Any, ip: str | None) -> None:
    """Send a test on one channel (even one switched off); ChannelFailed says why not."""
    send(db, box, channel, translate(TEST_TITLE), translate(TEST_TEXT))
    audit.record(db, "notifications.test_sent", actor=actor, ip=ip, details={"channel": channel})
