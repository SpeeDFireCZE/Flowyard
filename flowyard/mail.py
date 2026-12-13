# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance's own mail server (Settings → Email; the owner, 3. 12.): what Flowyard sends for itself, such as
invitations, a forgotten password and notifications, goes through it. Not the step Send email, whose server is a
credential of the workflow's project.

- Its values are instance settings under "mail."; the password is kept encrypted (SecretBox) and never shown, an
  empty one keeps the stored one, and changing the server or the user asks for it again (as LDAP's bind password).
- Only the admins of the instance set it. Its server may be on the local network (it is theirs to choose), so no
  guard of private addresses stands here, unlike a workflow's steps.
- send() sends one plain email; MailFailed says the server's words, never the password."""
from __future__ import annotations

import dataclasses
import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import audit, i18n, instance_settings
from .auth.checks import MAX_SECRET, PASSWORD_AGAIN, TOO_LONG
from .credentials.service import service_host
from .i18n_keys import N_
from .models import Setting, User, utcnow
from .models.users import ADMIN_ROLES
from .nodes.services.email import _client
from .projects import FieldProblem, Invalid
from .roles import Forbidden
from .secret_box import SecretBox, SecretBoxError

KEY_PREFIX = "mail."
FIELDS = ("host", "port", "security", "user", "sender")
PASSWORD_KEY = "mail.password"
SECURITIES = ("starttls", "tls", "none")
DEFAULT_PORTS = {"starttls": 587, "tls": 465, "none": 25}
MAX_TEXT = 320
TIMEOUT = 30.0

NOT_YOURS = N_("Only an admin of the instance sets the mail server.")
FILL_IN = N_("Fill this in.")
BAD_HOST = N_("Enter a server's name or IP address, without a port or a scheme.")
BAD_PORT = N_("Enter a port from 1 to 65535, or leave it empty.")
BAD_SECURITY = N_("Choose one of the offered ways.")
BAD_ADDRESS = N_("Enter one email address, such as flowyard@example.com or \"Flowyard\" <flowyard@example.com>.")
TEST_SUBJECT = N_("Flowyard: a test email")
TEST_TEXT = N_("This is a test email from Flowyard. Its mail server works.")


class NotConfigured(Exception):
    """No mail server is set: what would send mail stays off."""


class MailFailed(Exception):
    """The server could not be reached or refused the email; `detail` is its words (never the password)."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclasses.dataclass(frozen=True)
class Letter:
    """One plain email made ready to send once what it records is committed (review of 3. 12., 2)."""
    to: str
    subject: str
    text: str


@dataclasses.dataclass(frozen=True)
class MailConfig:
    host: str
    port: int | None  # None: the security's own (587, 465, 25)
    security: str
    user: str
    sender: str
    password_set: bool

    @property
    def port_used(self) -> int:
        return self.port or DEFAULT_PORTS[self.security]


def config(db: Session) -> MailConfig | None:
    """The mail server, or None while none is set."""
    values = {field: instance_settings.get(db, KEY_PREFIX + field) or "" for field in FIELDS}
    if not values["host"]:
        return None
    row = db.get(Setting, PASSWORD_KEY)
    return MailConfig(host=values["host"], port=int(values["port"]) if values["port"].isdigit() else None,
                      security=values["security"] if values["security"] in SECURITIES else SECURITIES[0],
                      user=values["user"], sender=values["sender"], password_set=row is not None and row.is_secret)


def _require_admin(actor: User) -> None:
    if not isinstance(actor, User) or actor.instance_role not in ADMIN_ROLES or actor.disabled:
        raise Forbidden(NOT_YOURS)


def _one_address(text: str) -> Address | None:
    """The one address of `text` (bare, <address> or "Name" <address>), or None."""
    if not text or any(sign in text for sign in "\r\n") or len(text) > MAX_TEXT:
        return None
    found = getaddresses([text])
    if len(found) != 1:
        return None
    name, spec = found[0]
    local, at, domain = spec.rpartition("@")
    if not (local and at and "." in domain) or "@" in local:
        return None
    try:
        return Address(display_name=name, addr_spec=spec)
    except (ValueError, IndexError):
        return None


def _values(changes: dict[str, object]) -> tuple[dict[str, str], list[FieldProblem]]:
    text = {field: str(changes.get(field) or "").strip() for field in FIELDS}
    found: list[FieldProblem] = []
    host = service_host(text["host"]) if text["host"] else None
    if not text["host"]:
        found.append(FieldProblem("host", FILL_IN))
    elif host is None or len(text["host"]) > MAX_TEXT:
        found.append(FieldProblem("host", BAD_HOST))
    text["host"] = host or text["host"]
    if text["port"] and not (text["port"].isascii() and text["port"].isdigit() and 1 <= int(text["port"]) <= 65535):
        found.append(FieldProblem("port", BAD_PORT))
    text["security"] = text["security"].lower() or SECURITIES[0]
    if text["security"] not in SECURITIES:
        found.append(FieldProblem("security", BAD_SECURITY))
    if len(text["user"]) > MAX_TEXT:
        found.append(FieldProblem("user", TOO_LONG, {"max": MAX_TEXT}))
    if not text["sender"]:
        found.append(FieldProblem("sender", FILL_IN))
    elif _one_address(text["sender"]) is None:
        found.append(FieldProblem("sender", BAD_ADDRESS))
    return text, found


def save(db: Session, actor: User, changes: dict[str, object], *, box: SecretBox, ip: str | None) -> MailConfig:
    """Set the mail server: FIELDS, password (empty: keep the stored one) and forget_password. Invalid with the
    problems at their fields."""
    _require_admin(actor)
    before = config(db)
    values, found = _values(changes)
    password = str(changes.get("password") or "")
    forget = bool(changes.get("forget_password"))
    if len(password) > MAX_SECRET:
        found.append(FieldProblem("password", TOO_LONG, {"max": MAX_SECRET}))
    elif (not password and not forget and before is not None and before.password_set
          and (values["host"], values["user"], values["security"], values["port"])
          != (before.host, before.user, before.security, str(before.port or ""))):  # in the clear or by another
        # door too (security audit of 12. 12.: the password was kept when only the security or the port changed)
        found.append(FieldProblem("password", PASSWORD_AGAIN))
    if found:
        order = (*FIELDS, "password")
        raise Invalid(sorted(found, key=lambda problem: order.index(problem.field)))
    changed = [field for field in FIELDS
               if values[field] != (str(getattr(before, field) or "") if before is not None else "")]
    for field in FIELDS:
        if values[field]:
            instance_settings.set(db, KEY_PREFIX + field, values[field])
        else:
            instance_settings.remove(db, KEY_PREFIX + field)
    if password:
        instance_settings.set_secret(db, PASSWORD_KEY, password, box)
        changed.append("password")
    elif forget and instance_settings.remove(db, PASSWORD_KEY):
        changed.append("password")
    if changed:
        audit.record(db, "settings.email_saved", actor=actor, target_type="settings", target_id="email", ip=ip,
                     details={"changed": changed, "host": values["host"]})
    return config(db)  # type: ignore[return-value]


def turn_off(db: Session, actor: User, *, ip: str | None) -> None:
    """Forget the mail server, its password too: what sends mail stays off."""
    _require_admin(actor)
    if db.execute(delete(Setting).where(Setting.key.like(KEY_PREFIX + "%"))).rowcount:
        audit.record(db, "settings.email_turned_off", actor=actor, target_type="settings", target_id="email", ip=ip)


def _said(problem: str | None, tell: bool) -> None:
    """The server took an e-mail, or failed: Settings → Notifications tells of a change (plan 31). Not for the
    notifications' own e-mails (tell=False): their failure would be told through the failing channel (review M8)."""
    if tell:
        from .notifications import events

        events.mail_said(problem)


def prepare(db: Session, box: SecretBox, *, tell: bool = True) -> tuple[MailConfig, str | None]:
    """The server and its password, read before any sending (so no session is held while it sends). NotConfigured
    without a server; MailFailed when the stored password cannot be read."""
    found = config(db)
    if found is None:
        raise NotConfigured()
    try:
        return found, instance_settings.get_secret(db, PASSWORD_KEY, box) if found.password_set else None
    except SecretBoxError:  # a wrong password would only say "authentication failed" (review of 3. 12., 12)
        said = "the stored password could not be read: enter it again in Settings → Email"
        _said(said, tell)
        raise MailFailed(said) from None


def send_prepared(found: MailConfig, password: str | None, to: str, subject: str, text: str, *,
                  timeout: float = TIMEOUT, tell: bool = True) -> None:
    """Send one plain email with a prepared server; MailFailed when it cannot be reached or refuses it. An address
    the server refuses is no outage of the server (review M8)."""
    recipient, sender = _one_address(to), _one_address(found.sender)
    if recipient is None or sender is None:
        raise MailFailed(f"bad address: {to if recipient is None else found.sender}"[:300])
    message = EmailMessage()
    message["From"], message["To"] = sender, recipient
    message["Subject"] = " ".join(subject.split())
    message["Date"] = format_datetime(utcnow())
    message["Message-ID"] = make_msgid(domain=sender.domain or "flowyard.invalid")
    message.set_content(text)
    try:
        with _client(found.security, found.host, found.port_used, found.host, timeout) as client:
            if found.security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if found.user:
                client.login(found.user, password or "")
            client.send_message(message, from_addr=sender.addr_spec, to_addrs=[recipient.addr_spec])
    except smtplib.SMTPRecipientsRefused as error:
        _said(None, tell)  # it answered: it works
        raise MailFailed(f"{type(error).__name__}: {error}"[:300]) from None
    except (smtplib.SMTPException, OSError, ssl.SSLError) as error:
        said = f"{type(error).__name__}: {error}"
        if password:
            said = said.replace(password, "••••")
        _said(said[:300], tell)
        raise MailFailed(said[:300]) from None
    _said(None, tell)


def send(db: Session, to: str, subject: str, text: str, *, box: SecretBox, timeout: float = TIMEOUT) -> None:
    """Send one plain email to the address `to`. NotConfigured without a server; MailFailed when the server cannot
    be reached or refuses it."""
    found, password = prepare(db, box)
    send_prepared(found, password, to, subject, text, timeout=timeout)


def deliver(db: Session, letter: Letter, *, box: SecretBox, timeout: float = TIMEOUT) -> None:
    send(db, letter.to, letter.subject, letter.text, box=box, timeout=timeout)


def test_letter(db: Session, actor: User, to: str, *, ip: str | None) -> Letter:
    """The admin's test email to `to` (Invalid when it is no address), in the instance's language, recorded; the
    caller commits and then sends it (review of 3. 12., 2)."""
    _require_admin(actor)
    address = str(to or "").strip()
    if _one_address(address) is None:
        raise Invalid([FieldProblem("to", BAD_ADDRESS)])
    language = instance_settings.instance_language(db)
    audit.record(db, "settings.email_tested", actor=actor, target_type="settings", target_id="email", ip=ip,
                 details={"to": address})
    return Letter(address, i18n.translate(TEST_SUBJECT, language), i18n.translate(TEST_TEXT, language))


def send_test(db: Session, actor: User, to: str, *, box: SecretBox, ip: str | None) -> None:
    """test_letter() sent at once (for manage.py and the tests)."""
    deliver(db, test_letter(db, actor, to, ip=ip), box=box)
