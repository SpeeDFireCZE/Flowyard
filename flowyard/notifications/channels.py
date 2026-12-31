# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the instance's notifications go (plan 31, Task 3; the owner, 4. 12.: for the whole instance): Settings →
Notifications sets e-mail (addresses, through the instance's mail server of Settings → Email: these are the
instance's own messages), Telegram (a bot's token and a chat ID), Discord (a webhook) and ntfy (a server, a topic, an
optional token, a priority). Each on or off, with Test and save. The secrets are kept encrypted (instance_settings'
secrets) and never shown again; a secret field left empty keeps the stored one. The admin's channels may be internal
addresses: the admin is trusted, the workflows' guard of internal hosts does not apply."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import Any

from sqlalchemy.orm import Session

from .. import audit, instance_settings, mail
from ..credentials.kinds import NTFY_SERVER
from ..credentials.runtime import mask, request_failed
from ..i18n import translate, translate_with
from ..i18n_keys import N_
from ..models import Setting
from ..net import client as http
from ..net.hosts import is_web_address
from ..nodes.services import chat
from ..nodes.services.notify import PRIORITIES
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBox, SecretBoxError

log = logging.getLogger("flowyard.notifications")

CHANNELS = ("email", "telegram", "discord", "ntfy")
FIELDS: dict[str, tuple[str, ...]] = {"email": ("to",), "telegram": ("token", "chat_id"),
                                      "discord": ("webhook_url",), "ntfy": ("server", "topic", "token", "priority")}
SECRETS = {("telegram", "token"), ("discord", "webhook_url"), ("ntfy", "token")}
TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")
ANYWHERE = ["0.0.0.0/0", "::/0"]  # the admin's own addresses (see the module)
TIMEOUT = 20.0
TELEGRAM_MAX, DISCORD_MAX = 4096, 2000  # the longest message each takes

BAD_ADDRESSES = N_("Enter email addresses separated by commas.")
NEEDED = N_("Fill this in.")
BAD_URL = N_("Enter an address that starts with https:// or http://.")
BAD_TOPIC = N_("A topic is letters, digits, - and _ (at most 64).")
BAD_PRIORITY = N_("Choose a priority.")
REFUSED = N_("{service} refused the message: {detail}")
NOT_REACHED = N_("{service} did not take the message: {why_said}")
NO_MAIL_SERVER = N_("Settings → Email has no mail server.")
STORED_SECRET_LOST = N_("A stored secret cannot be read with this encryption key: enter it again.")
TEST_TITLE = N_("A test of Flowyard's notifications")
TEST_TEXT = N_("If you read this, notifications reach you here.")


class ChannelFailed(Exception):
    """A channel did not take the message: an English text key and its values, never a secret. `some_took_it`: of several
    addresses."""

    def __init__(self, key: str, values: dict[str, Any] | None = None, *, some_took_it: bool = False) -> None:
        self.key, self.values, self.some_took_it = key, values or {}, some_took_it
        super().__init__(translate_with(key, "en", **self.values))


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


def is_set(db: Session, channel: str) -> bool:
    """Whether the channel has what it needs to send, on or off."""
    kept = {field: _kept(db, channel, field) for field in FIELDS[channel]}
    plain = {field: instance_settings.get(db, _key(channel, field)) for field in FIELDS[channel] if (channel, field) not in SECRETS}
    return not _problems(channel, {field: value for field, value in plain.items() if value}, kept)


def addresses(text: str) -> list[str] | None:
    """The addresses of a list with commas or lines; None when one is none, or there is none."""
    parts = [part.strip() for part in re.split(r"[,\n]", text or "") if part.strip()]
    found = [mail._one_address(part) for part in parts]
    return None if not parts or any(one is None for one in found) else [one.addr_spec for one in found if one]


def _url(text: str) -> bool:
    return len(text) <= 2000 and is_web_address(text)


def _problems(channel: str, values: dict[str, str], stored: dict[str, bool]) -> list[FieldProblem]:
    """What does not hold."""
    problems = []
    if channel == "email" and addresses(values.get("to", "")) is None:
        problems.append(FieldProblem("to", BAD_ADDRESSES))
    if channel == "telegram":
        if not values.get("token") and not stored.get("token"):
            problems.append(FieldProblem("token", NEEDED))
        if not 0 < len(values.get("chat_id", "").strip()) <= 64:
            problems.append(FieldProblem("chat_id", NEEDED))
    if channel == "discord" and not (_url(values.get("webhook_url", "")) or
                                     (not values.get("webhook_url") and stored.get("webhook_url"))):
        problems.append(FieldProblem("webhook_url", BAD_URL))
    if channel == "ntfy":
        if values.get("server") and not _url(values["server"]):
            problems.append(FieldProblem("server", BAD_URL))
        if not TOPIC.fullmatch(values.get("topic", "").strip()):
            problems.append(FieldProblem("topic", BAD_TOPIC))
        if values.get("priority", "default") not in PRIORITIES:
            problems.append(FieldProblem("priority", BAD_PRIORITY))
    return problems


def save(db: Session, box: SecretBox, channel: str, values: dict[str, str], *, actor: Any, ip: str | None,
         check: bool = False) -> None:
    """A channel's values (the admins of the instance; the route checks); Invalid by field. One switched off is
    only kept, unless it is to `check`."""
    stored = {field: _kept(db, channel, field) for field in FIELDS[channel]}
    values = {key: str(value or "").strip() for key, value in values.items()}
    problems = _problems(channel, values, stored) if check or values.get("on") == "1" else []
    # ntfy's kept token is for the server it was entered for, switched on or off (security audit of 12. 12.); another
    # server takes a token typed, or none with Forget the stored token (code review: it could not be taken away)
    forget = channel == "ntfy" and values.get("forget_token") == "1" and not values.get("token")
    if channel == "ntfy" and stored.get("token") and not values.get("token") and not forget \
            and values.get("server", "") != (instance_settings.get(db, _key("ntfy", "server")) or ""):
        problems.append(FieldProblem("token", instance_settings.SECRET_AGAIN))
    if problems:
        raise Invalid(problems)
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
                value = ", ".join(addresses(value) or []) or value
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
    secrets = [one for one in secrets if one]
    try:
        answer = http.send("POST", url, params=[], headers=list(headers), json_body=body, timeout=TIMEOUT,
                           allowed=ANYWHERE, form="json", follow=False)  # 301 to 303 make a GET of it, without the message
    except http.RequestFailed as failed:
        raise ChannelFailed(NOT_REACHED, {"service": service, **request_failed(failed, secrets).said()}) from None
    if answer.status >= 400:
        found = answer.fields
        said = found.get("description") or found.get("message") or found.get("error") or ""  # each in its own word
        raise ChannelFailed(REFUSED, {"service": service, "detail": f"HTTP {answer.status} {mask(str(said), secrets)[:200]}"
                                      .strip()})


def _email(found: Any, password: str | None, to: list[str], title: str, text: str) -> None:
    """Every address gets it, whichever fails (review M11); the failures said together."""
    failed = []
    for address in to:
        try:
            mail.send_prepared(found, password, address, title, text, tell=False)
        except mail.MailFailed as error:
            failed.append(str(error)[:200])
    if failed:
        raise ChannelFailed(REFUSED, {"service": "Email", "detail": "; ".join(failed)[:300]}, some_took_it=len(failed) < len(to))


def prepared(db: Session, box: SecretBox, channel: str, title: str, text: str, *, to: str | None = None) -> Callable[[], None]:
    """What sends the message, with everything read from the database first: no session is held while it sends
    (review M11). `to`: other addresses of an e-mail than the channel's."""
    if channel == "email":
        if to is None:
            to = instance_settings.get(db, _key("email", "to")) or ""
        try:
            found, password = mail.prepare(db, box, tell=False)
        except mail.NotConfigured:
            raise ChannelFailed(NO_MAIL_SERVER) from None
        except mail.MailFailed as failed:
            raise ChannelFailed(REFUSED, {"service": "Email", "detail": str(failed)[:300]}) from None
        people = [one.strip() for one in to.split(",") if one.strip()]
        return lambda: _email(found, password, people, title, text)
    if channel == "telegram":
        token = _secret(db, box, "telegram", "token")
        body = {"chat_id": instance_settings.get(db, _key("telegram", "chat_id")),
                "text": (f"{title}\n\n{text}" if title else text)[:TELEGRAM_MAX]}
        return lambda: _post("Telegram", f"{chat.TELEGRAM_API}/bot{token}/sendMessage", body, [token])
    if channel == "discord":
        address = _secret(db, box, "discord", "webhook_url")
        # at most Discord's length; a workflow's name brings in no @everyone (review M12)
        content = f"**{title}**\n{text}" if title else text
        body = {"content": content[:DISCORD_MAX], "allowed_mentions": {"parse": []}}
        return lambda: _post("Discord", address, body, [address])
    token = _secret(db, box, "ntfy", "token")
    server = (instance_settings.get(db, _key("ntfy", "server")) or NTFY_SERVER).rstrip("/")
    priority = instance_settings.get(db, _key("ntfy", "priority")) or "default"
    body = {"topic": instance_settings.get(db, _key("ntfy", "topic")), "title": title, "message": text,
            "priority": PRIORITIES.get(priority, 3)}
    headers = [("Authorization", f"Bearer {token}")] if token else []
    return lambda: _post("ntfy", server + "/", body, [token], headers)


def send_all(database: Any, box: SecretBox, title: str, text: str) -> dict[str, str]:
    """The message on every channel that is on: {channel: "sent" or what went wrong}; one failing leaves the
    others, and is logged."""
    said: dict[str, str] = {}
    for channel in CHANNELS:
        try:
            with database.session() as db:
                if instance_settings.get(db, _key(channel, "on")) != "1":
                    continue
                deliver = prepared(db, box, channel, title, text)
            deliver()
            said[channel] = "sent"
        except ChannelFailed as failed:
            said[channel] = str(failed)
            log.warning("a notification did not go out by %s: %s", channel, failed)
        except Exception as error:  # noqa: BLE001 - said by its kind only: its words could carry a secret
            said[channel] = type(error).__name__
            log.warning("a notification did not go out by %s: %s", channel, type(error).__name__)
    return said


def test_and_save(db: Session, box: SecretBox, channel: str, values: dict[str, str], *, actor: Any, ip: str | None) -> None:
    """Send a test on one channel (even one switched off) with these values, and keep them when it goes out;
    Invalid and ChannelFailed say why not. Nothing of the database is held while it goes."""
    save(db, box, channel, values, actor=actor, ip=ip, check=True)
    deliver = prepared(db, box, channel, translate(TEST_TITLE), translate(TEST_TEXT))
    db.rollback()
    deliver()
    save(db, box, channel, values, actor=actor, ip=ip, check=True)
    audit.record(db, "notifications.test_sent", actor=actor, ip=ip, details={"channel": channel})
