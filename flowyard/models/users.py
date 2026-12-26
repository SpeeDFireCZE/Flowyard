# SPDX-License-Identifier: AGPL-3.0-or-later
"""People who sign in, and their server-side sessions."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, UTCDateTime, utcnow

# The instance knows admins and members only; "owner" is a role in a project or a workflow
# (design of roles and workflow permissions, W1; migration 0009).
INSTANCE_ROLES = ("admin", "member")
# The roles that run the instance: its settings and its users.
ADMIN_ROLES = ("admin",)
THEMES = ("dark", "light")
# A user's exception to their groups for API keys of their own (None: as the groups say).
API_KEY_OVERRIDES = ("allow", "deny")


class User(Base):
    __tablename__ = "users"
    # One account per entry of a directory or subject of a provider (NULL, the local accounts, repeats).
    # A step names an account by number: SQLite never gives one again (PostgreSQL never does).
    __table_args__ = (UniqueConstraint("auth_source", "external_id", name="uq_users_auth_source_external_id"),
                      {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Always stored normalized (flowyard.accounts.normalize_email), so the unique constraint
    # is case-insensitive on every backend.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    instance_role: Mapped[str] = mapped_column(String(20), default="member")
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    auth_source: Mapped[str] = mapped_column(String(20), default="local")  # local, ldap or oidc
    # LDAP: the entry's DN; OIDC: "<issuer>|<subject>".
    external_id: Mapped[str | None] = mapped_column(String(1000), default=None)
    # LDAP: the directory's own number of the entry, which stays when it is moved (auth/external.py); kept at a sign-in.
    directory_number: Mapped[str | None] = mapped_column(String(64), default=None, unique=True)
    # An OpenID Connect account an admin created beforehand: the provider it is linked through at its
    # first sign-in (then None again). The provider's deletion sets it to None.
    link_provider_id: Mapped[int | None] = mapped_column(ForeignKey("oidc_providers.id", ondelete="SET NULL"),
                                                         default=None, index=True)
    # None = follow the instance's default language.
    language: Mapped[str | None] = mapped_column(String(20), default=None)
    # One of THEMES; None = the default, dark. Pages before sign-in are always dark.
    theme: Mapped[str | None] = mapped_column(String(10), default=None)
    # One of API_KEY_OVERRIDES; None = may have keys of their own if one of their groups may.
    # The admins of the instance always may.
    api_keys_override: Mapped[str | None] = mapped_column(String(10), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # SHA-256 hex of the cookie token
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    # What the person sees of it in My account (plan 86)
    created_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=utcnow)
    seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=utcnow)  # written now and then (web_sessions.SEEN_EVERY)
    ip: Mapped[str | None] = mapped_column(String(64), default=None)  # of its last request
    agent: Mapped[str | None] = mapped_column(String(300), default=None)  # what the browser says it is

    user: Mapped[User] = relationship()


class PasswordLink(Base):
    """A link to set an account's password (spec 2026-12-03-flowyard-invitations-and-forgotten-password-design.md):
    an invitation or a forgotten password. Only the SHA-256 of the link's token is kept; it works once, until
    expires_at. It goes with the account."""
    __tablename__ = "password_links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # invite or reset
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class UserPreference(Base):
    """An account's own choices of the interface that the accounts' table does not hold (plan 51; apart from users,
    so that table keeps its columns): the side panel folded or expanded (None: as the instance); motion on or off
    (None: as the system asks) and the background lively or calm (None: as the page has it; the owner, 7. 12.)."""
    __tablename__ = "user_preferences"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    sidebar: Mapped[str | None] = mapped_column(String(12), default=None)
    motion: Mapped[str | None] = mapped_column(String(8), default=None)
    backdrop: Mapped[str | None] = mapped_column(String(8), default=None)


class DirectoryGone(Base):
    """An LDAP account the directory no longer has, disabled by the daily check (plan 47): when it was found gone.
    Apart from users, so the accounts' table keeps its columns; the account deleted takes it along."""
    __tablename__ = "directory_gone"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    found_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
