# SPDX-License-Identifier: AGPL-3.0-or-later
"""API keys and the log of the requests made with them (design of users and API keys, R7-R13).

Keys only read: no key changes anything (the owner's decision, 26 November 2026). A personal key
belongs to its user and reads what that user may see; a service key belongs to the instance (no
user) and reads within the scopes it was given. The database keeps only the SHA-256 of a key and
a short preview to recognise it by, never the key."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, ForeignKey, Index, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, code_point_string, utcnow

API_KEY_KINDS = ("personal", "service")
# What a service key with "only these" may read. A scope added in a later version stays off for
# the keys that exist: they keep the list they were given.
API_SCOPES = ("workflows:read", "executions:read", "insights:read", "projects:read", "users:read", "credentials:read")
# The scopes of a key that may read everything (["*"]): every read scope, those added later included.
ALL_SCOPES = "*"

MAX_API_KEY_NAME = 60
MAX_API_PATH = 300


class ApiKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        # A personal key goes with its user (ON DELETE CASCADE below); a service key has no user,
        # so deleting the one who created it leaves it working.
        CheckConstraint("(kind = 'personal' AND user_id IS NOT NULL) OR (kind = 'service' AND user_id IS NULL)",
                        name="kind_owner"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # one of API_KEY_KINDS
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    name: Mapped[str] = mapped_column(code_point_string(MAX_API_KEY_NAME))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)  # SHA-256 hex of the whole key
    preview: Mapped[str] = mapped_column(String(16))  # the first characters after the key's prefix
    # [ALL_SCOPES] or a list of API_SCOPES; a personal key ignores it (its user's rights apply).
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Limited to the projects and workflows of api_key_projects / api_key_workflows (K1, K6): with
    # none of them left such a key reads nothing; a key never limited reads what its rights allow.
    limited: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    disabled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ApiRequest(Base):
    """One request made with a key that exists (also a refused one). Rows outlive their key:
    revoking it leaves key_id NULL and the name it had."""
    __tablename__ = "api_requests"
    __table_args__ = (Index("ix_api_requests_key_id_at", "key_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    key_id: Mapped[int | None] = mapped_column(ForeignKey("api_keys.id", ondelete="SET NULL"), default=None)
    key_name: Mapped[str] = mapped_column(String(MAX_API_KEY_NAME))
    # The key's user at the time (NULL: a service key). SET NULL rather than no foreign key:
    # SQLite gives a new account the id of a deleted one, which must not inherit the log. The
    # index lets deleting a user find its rows without reading the whole log.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None,
                                                 index=True)
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(MAX_API_PATH))  # without the query string
    status: Mapped[int] = mapped_column(Integer)
    client_ip: Mapped[str | None] = mapped_column(String(64), default=None)
    duration_ms: Mapped[int] = mapped_column(Integer)


class ApiKeyProject(Base):
    """A project a limited key reads (all its workflows, later ones too)."""

    __tablename__ = "api_key_projects"

    key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True,
                                            index=True)


class ApiKeyWorkflow(Base):
    """A workflow a limited key reads, wherever it lies."""

    __tablename__ = "api_key_workflows"

    key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), primary_key=True,
                                             index=True)
