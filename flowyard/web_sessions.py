# SPDX-License-Identifier: AGPL-3.0-or-later
"""Server-side sessions: created at sign-in, looked up on every request, ended at sign-out
and whenever an account change must end them (disable, delete, role or password change).

The cookie holds a random token; the table stores only its SHA-256, so neither a database
dump nor a log contains a usable session.

A session of an account from LDAP or OpenID Connect lasts at most FLOWYARD_EXTERNAL_SESSION_HOURS
(design of sign-in through LDAP and OpenID Connect, S6): without a periodic sync of the directory, a
person removed from it would otherwise keep their rights for as long as a local session lasts.

My account shows the person where they are signed in (plan 86): since when, when last, from where and in which browser; the
last three are written at most every SEEN_EVERY, and gone with the session."""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.orm import Session

from .db import removed
from .models import User, UserSession, utcnow

SEEN_EVERY = timedelta(minutes=5)
MAX_AGENT = 300


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def lifetime(user: User, *, max_age: timedelta, external_max_age: timedelta) -> timedelta:
    """How long a new session of the account lasts: max_age, for an account from a directory or an
    identity provider at most external_max_age."""
    return max_age if user.auth_source == "local" else min(max_age, external_max_age)


def create_session(db: Session, user: User, *, max_age: timedelta, ip: str | None = None, agent: str | None = None) -> str:
    """Add a session that lasts `max_age` (the caller's transaction commits it) and return the cookie token."""
    now = utcnow()
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))  # housekeeping
    token = secrets.token_urlsafe(32)
    db.add(UserSession(id=secrets.token_hex(16), token_hash=_hash(token), user_id=user.id, expires_at=now + max_age, created_at=now,
                       **_last_use(now, ip, agent)))
    return token


def _last_use(now: datetime, ip: str | None, agent: str | None) -> dict[str, object]:
    """What is kept of it, cut to its columns."""
    return {"seen_at": now, "ip": (ip or "")[:64] or None, "agent": (agent or "")[:MAX_AGENT] or None}


def needs_seen(row: UserSession, now: datetime) -> bool:
    return row.seen_at is None or now - row.seen_at >= SEEN_EVERY


def seen(db: Session, session_id: str, now: datetime, *, ip: str | None, agent: str | None) -> None:
    """The session is used: when, from where and in which browser. Of requests that come together one writes it."""
    due = or_(UserSession.seen_at.is_(None), UserSession.seen_at <= now - SEEN_EVERY)
    db.execute(update(UserSession).where(UserSession.id == session_id, due).values(**_last_use(now, ip, agent))
               .execution_options(synchronize_session=False))


def resolve(db: Session, token: str | None) -> tuple[User, UserSession] | None:
    """The signed-in user and their session, or None (unknown, expired, user disabled)."""
    if not token:
        return None
    row = db.scalar(select(UserSession).where(UserSession.token_hash == _hash(token)))
    if row is None or row.expires_at <= utcnow():
        return None
    user = row.user
    if user is None or user.disabled:
        return None
    return user, row


def goes_on(db: Session, session_id: str | None) -> bool:
    """Whether the session is still there."""
    return session_id is not None and bool(db.scalar(select(exists().where(UserSession.id == session_id))))


def renew(db: Session, session_id: str) -> tuple[str, timedelta]:
    """Another cookie for the session, which goes on as long as it would have: the token, and how long that is. A copy
    of the old cookie opens nothing any more."""
    token = secrets.token_urlsafe(32)
    db.execute(update(UserSession).where(UserSession.id == session_id).values(token_hash=_hash(token)))
    ends = db.scalar(select(UserSession.expires_at).where(UserSession.id == session_id))
    return token, (ends or utcnow()) - utcnow()


def revoke(db: Session, session_id: str) -> None:
    db.execute(delete(UserSession).where(UserSession.id == session_id))


def of_user(db: Session, user_id: int) -> list[UserSession]:
    """The user's sessions still good, the one used last first."""
    never = UserSession.seen_at.is_(None)  # begun before anything of it was kept; the databases put NULL elsewhere each
    return list(db.scalars(select(UserSession).where(UserSession.user_id == user_id, UserSession.expires_at > utcnow())
                           .order_by(never, UserSession.seen_at.desc(), UserSession.id)))


def end_other(db: Session, user_id: int, session_id: str, *, own_id: str | None) -> UserSession | None:
    """End one session of the user, not the one they use (`own_id`); it as it was, None when there is no such one."""
    row = db.get(UserSession, session_id) if session_id != own_id else None
    if row is None or row.user_id != user_id or row.expires_at <= utcnow() or not removed(db, row):
        return None
    return row


def count_others(db: Session, user_id: int, session_id: str | None) -> int:
    """The user's sessions still good besides `session_id` (My account: sign out everywhere else)."""
    query = select(func.count()).select_from(UserSession).where(UserSession.user_id == user_id,
                                                                UserSession.expires_at > utcnow())
    if session_id is not None:
        query = query.where(UserSession.id != session_id)
    return db.scalar(query) or 0


def revoke_user_sessions(db: Session, user_id: int, *, keep_session_id: str | None = None) -> int:
    """End every session of a user (optionally except the current one)."""
    query = delete(UserSession).where(UserSession.user_id == user_id)
    if keep_session_id is not None:
        query = query.where(UserSession.id != keep_session_id)
    return db.execute(query).rowcount or 0
