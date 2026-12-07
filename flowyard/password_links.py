# SPDX-License-Identifier: AGPL-3.0-or-later
"""Links to set a password: an invitation and a forgotten password (spec
2026-12-03-flowyard-invitations-and-forgotten-password-design.md; the owner, 3. 12.).

- make() makes a link of an account (an invitation for 7 days, a forgotten password for an hour) and ends the
  account's earlier link of that kind; only the SHA-256 of its token is kept. find() is the link while it works;
  use() sets the password once, ends every session of the account and every link of it.
- invite() sends an invitation; forgot() answers a forgotten password: a local account gets a link, an account from
  LDAP or SSO a message that it changes its password there, an unknown address nothing. The page that asks says the
  same to all, so nobody learns who has an account here.
- Both need the mail server (Settings → Email) and FLOWYARD_PUBLIC_URL, the address the links take (available())."""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import accounts, audit, i18n, instance_settings, mail, web_sessions
from .i18n_keys import N_
from .login_throttle import RateLimiter
from .models import OidcProvider, PasswordLink, User, utcnow
from .projects import FieldProblem, Invalid
from .secret_box import SecretBox

log = logging.getLogger(__name__)

LIFETIMES = {"invite": timedelta(days=7), "reset": timedelta(hours=1)}
PER_ADDRESS = 3  # forgotten passwords asked for one address an hour
PER_CLIENT = 10  # and from one client
_by_address = RateLimiter(limit=PER_ADDRESS, window_seconds=3600)
_by_client = RateLimiter(limit=PER_CLIENT, window_seconds=3600)

NOT_THE_SAME = N_("The two passwords differ.")
SEND_FAILED = N_("The account is made, but its invitation was not sent: {detail}. Send it again from the account's menu.")
INVITE_SUBJECT = N_("Flowyard: your account")
INVITE_TEXT = N_("{admin} made you an account in Flowyard.\n\nSet your password here (the link holds for 7 days "
                 "and works once):\n{link}\n\nThen sign in with {email}.")
RESET_SUBJECT = N_("Flowyard: a new password")
RESET_TEXT = N_("Somebody asked for a new password of your account in Flowyard ({email}).\n\nSet it here (the link "
                "holds for an hour and works once):\n{link}\n\nIf it was not you, do nothing: your password stays.")
ELSEWHERE_TEXT = N_("Somebody asked for a new password of your account in Flowyard ({email}).\n\nYour account signs "
                    "in through {way}, so its password is changed there, not in Flowyard. Ask its admin if you need "
                    "help.\n\nIf it was not you, do nothing.")
THROUGH_LDAP = N_("LDAP (your organization's directory)")
THROUGH_PROVIDER = N_("the sign-in provider {name}")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def forget_limits() -> None:
    """For the tests: the limits of asking start again."""
    global _by_address, _by_client
    _by_address = RateLimiter(limit=PER_ADDRESS, window_seconds=3600)
    _by_client = RateLimiter(limit=PER_CLIENT, window_seconds=3600)


def available(db: Session, public_origin: str | None) -> bool:
    """Whether links can be sent: a mail server, and the public address they take."""
    return bool(public_origin) and mail.config(db) is not None


def make(db: Session, user: User, kind: str, *, actor: User | None, keep_earlier: bool = False) -> str:
    """A new link of `kind` for the account (its earlier one of that kind ends, unless kept); the token, which is
    kept nowhere."""
    if not keep_earlier:
        db.execute(delete(PasswordLink).where(PasswordLink.user_id == user.id, PasswordLink.kind == kind))
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.add(PasswordLink(user_id=user.id, kind=kind, token_hash=_hash(token), created_at=now,
                        expires_at=now + LIFETIMES[kind], created_by=actor.id if actor is not None else None))
    db.flush()
    return token


def find(db: Session, token: str) -> PasswordLink | None:
    """The link while it works: not used, not past its time, of an enabled local account."""
    if not token or len(token) > 200:
        return None
    link = db.scalar(select(PasswordLink).where(PasswordLink.token_hash == _hash(token)))
    if link is None or link.expires_at <= utcnow():
        return None
    user = db.get(User, link.user_id)
    return link if user is not None and user.auth_source == "local" and not user.disabled else None


def use(db: Session, token: str, password: str, again: str, *, ip: str | None) -> User | None:
    """Set the password from the link: None when the link no longer works; Invalid for the password's problems.
    Every session and every link of the account end."""
    link = find(db, token)
    if link is None:
        return None
    problem = accounts.password_problem(password)
    if problem is not None:
        raise Invalid([FieldProblem("password", problem, {"min": accounts.MIN_PASSWORD_LENGTH}
                                    if "{min}" in problem else {})])
    if password != again:
        raise Invalid([FieldProblem("again", NOT_THE_SAME)])
    kind, user_id = link.kind, link.user_id
    # once, even twice at once: only the use that deletes the link goes on (review of 3. 12., 4)
    if not db.execute(delete(PasswordLink).where(PasswordLink.id == link.id)).rowcount:
        return None
    user = db.get(User, user_id)
    user.password_hash = accounts.hash_password(password)
    forget_links(db, user.id)
    db.flush()
    ended = web_sessions.revoke_user_sessions(db, user.id)
    from . import api_keys

    keys = api_keys.revoke_own_keys(db, user.id)  # a key made with a stolen session goes too (audit of 5. 12., I1)
    audit.record(db, "password.set_from_link", actor=user, target_type="user", target_id=user.id, ip=ip,
                 details={"kind": kind, "sessions_ended": ended, **({"api_access_ended": keys} if keys else {})})
    return user


def _language(db: Session, user: User) -> str:
    return user.language or instance_settings.instance_language(db)


def _address(public_origin: str, token: str) -> str:
    return f"{public_origin}/password/set?token={token}"


def forget_links(db: Session, user_id: int) -> None:
    """End every link of the account: its password set otherwise, or the account disabled (review of 3. 12., 3)."""
    db.execute(delete(PasswordLink).where(PasswordLink.user_id == user_id))


def invite(db: Session, actor: User, user: User, *, public_origin: str, ip: str | None) -> mail.Letter:
    """The account's invitation (its earlier one ends), recorded; the caller commits and then sends it
    (mail.deliver), so no write waits for the mail server (review of 3. 12., 2)."""
    token = make(db, user, "invite", actor=actor)
    language = _language(db, user)
    audit.record(db, "user.invited", actor=actor, target_type="user", target_id=user.id, ip=ip)
    return mail.Letter(user.email, i18n.translate(INVITE_SUBJECT, language),
                       i18n.translate_with(INVITE_TEXT, language, admin=actor.name,
                                           link=_address(public_origin, token), email=user.email))


def _way(db: Session, user: User, language: str) -> str:
    """How an account from elsewhere signs in, in words: LDAP, or its provider by name."""
    if user.auth_source == "ldap":
        return i18n.translate(THROUGH_LDAP, language)
    provider = db.get(OidcProvider, user.link_provider_id) if user.link_provider_id else None
    if provider is None and user.external_id:
        provider = db.scalar(select(OidcProvider).where(OidcProvider.issuer == user.external_id.split("|", 1)[0]))
    return i18n.translate_with(THROUGH_PROVIDER, language, name=provider.name if provider else "SSO")


def forgot(db: Session, email: str, *, public_origin: str, ip: str) -> mail.Letter | None:
    """Answer a forgotten password: the letter to send, decided and recorded here and sent by the caller after its
    answer and commit, so neither the answer's time nor a held write tells an account (review of 3. 12., 1 and 2).
    A link to a local account, a message to an account from LDAP or SSO, None to an unknown address or past the
    limits of asking."""
    address = accounts.login_address(email)
    if not address or _by_address.blocked(address) or _by_client.blocked(ip):
        return None
    _by_address.hit(address)
    _by_client.hit(ip)
    user = db.scalar(select(User).where(User.email == address))
    if user is None or user.disabled:
        return None
    language = _language(db, user)
    if user.auth_source == "local":
        # the earlier links stay (audit of 5. 12., M3): whoever asks for another's address cancels nothing; at most
        # PER_ADDRESS live at once, each an hour, and the use of one ends them all
        token = make(db, user, "reset", actor=None, keep_earlier=True)
        text = i18n.translate_with(RESET_TEXT, language, email=user.email, link=_address(public_origin, token))
    else:
        text = i18n.translate_with(ELSEWHERE_TEXT, language, email=user.email, way=_way(db, user, language))
    audit.record(db, "password.reset_requested", target_type="user", target_id=user.id, ip=ip,
                 details={"kind": "link" if user.auth_source == "local" else user.auth_source})
    return mail.Letter(user.email, i18n.translate(RESET_SUBJECT, language), text)


def deliver_later(database: Any, letter: mail.Letter, box: SecretBox) -> None:
    """Send a forgotten password's letter after the answer, in a session of its own; a failure goes to the log only
    (the page said the same to everybody)."""
    try:
        with database.session() as db:
            mail.deliver(db, letter, box=box)
    except (mail.MailFailed, mail.NotConfigured) as failed:
        log.warning("The email of a forgotten password was not sent: %s", getattr(failed, "detail", "no mail server"))
