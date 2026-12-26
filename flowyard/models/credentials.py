# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials (spec 2026-11-29-flowyard-credentials-design.md; plan 21; the 0.1 design's `credentials`
and its grants): a name and a type in a project, its values for production and, apart, for UAT, each
stored by the store of values (credentials/store.py: encrypted with the instance's key), and the hosts
each may be sent to."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import JSON, Base, UTCDateTime, code_point_string, utcnow

MAX_CREDENTIAL_NAME = 100
MAX_CREDENTIAL_NAME_KEY = 4 * MAX_CREDENTIAL_NAME
CREDENTIAL_TYPES = ("header", "bearer", "basic", "query", "secret",
                    "smtp", "ftp", "ssh", "smb", "postgres", "mysql",  # services (plan 22)
                    "imap",  # the email trigger (plan 23)
                    "telegram", "discord",  # chats (the owner, 3. 12.)
                    "ntfy",  # phone notifications through ntfy (plan 30)
                    "anthropic", "openai", "gemini", "ai_gateway",  # the step AI (plan 32)
                    "discord_bot",  # the start Discord message (plan 36)
                    "akamai",  # the step Akamai's EdgeGrid (plan 37)
                    "jira_cloud", "jira_dc",  # the steps of Jira (plan 70)
                    "oauth2")  # a generic OAuth2 client (plan 45)
CREDENTIAL_ROLES = ("user", "owner")  # a grant: use without seeing, or manage too (0.1 design)
CREDENTIAL_ENVIRONMENTS = ("production", "uat")


class Credential(Base):
    __tablename__ = "credentials"
    # AUTOINCREMENT on SQLite: an id is never given again, so a version that names a deleted credential
    # never reaches a new one (review of plan 17, I-4 and of plan 20, I5 met the same with workflows)
    __table_args__ = (UniqueConstraint("project_id", "name_key", name="uq_credentials_project_id_name_key"),
                      {"sqlite_autoincrement": True})

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(MAX_CREDENTIAL_NAME))
    name_key: Mapped[str] = mapped_column(code_point_string(MAX_CREDENTIAL_NAME_KEY))  # text_keys.fold(name)
    type: Mapped[str] = mapped_column(String(32))  # one of CREDENTIAL_TYPES
    # What the store of values keeps: the internal store an encrypted JSON object ("v1:<key id>:<token>")
    production_values: Mapped[str | None] = mapped_column(Text, default=None)
    uat_values: Mapped[str | None] = mapped_column(Text, default=None)
    production_hosts: Mapped[str] = mapped_column(Text, default="")  # one host or *.pattern a line
    uat_hosts: Mapped[str] = mapped_column(Text, default="")
    uat_uses_production: Mapped[bool] = mapped_column(Boolean, default=False)  # the explicit exception (M22)
    # One workflow of its project (plan 24, the checkbox For the whole project not ticked); NULL: the whole
    # project. CASCADE: a workflow purged takes it along, never leaving it to the whole project.
    workflow_id: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), default=None,
                                                    index=True)
    # Where its values are kept (plan 24): NULL in Flowyard (the columns above); a connection to a vault, refs
    # saying for each environment and field the secret there and whether Flowyard made it, and under which mark:
    # {"production": {"token": {"ref": "7#token", "own": true}}, "_mark": {"production": "7"}} (secrets/placing.py).
    # RESTRICT: a connection in use stays.
    store_id: Mapped[int | None] = mapped_column(ForeignKey("secret_stores.id", ondelete="RESTRICT"), default=None,
                                                 index=True)
    refs: Mapped[dict[str, Any] | None] = mapped_column(JSON, default=None)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SecretStore(Base):
    """A connection to a vault (plans 24 and 46): its own settings (addresses, paths, names), and how
    Flowyard signs in there (`secret`: the client secret, token, secret ID or access key, encrypted as credentials'
    values are, never shown again)."""
    __tablename__ = "secret_stores"
    __table_args__ = (UniqueConstraint("name", name="uq_secret_stores_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(16))  # infisical, vault, aws or azure
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    secret: Mapped[str | None] = mapped_column(Text, default=None)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SecretKey(Base):
    """The key a secret in a vault names a project or a workflow by (plan 24, secrets/keys.py): exactly one of
    them; made at random when first asked for, never changed, gone with its project or workflow."""
    __tablename__ = "secret_keys"
    __table_args__ = (
        CheckConstraint("(project_id IS NOT NULL AND workflow_id IS NULL) OR (project_id IS NULL AND workflow_id IS NOT NULL)",
                        name="project_or_workflow"),
        UniqueConstraint("key", name="uq_secret_keys_key"),
        UniqueConstraint("project_id", name="uq_secret_keys_project_id"),
        UniqueConstraint("workflow_id", name="uq_secret_keys_workflow_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), default=None)
    workflow_id: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), default=None)
    key: Mapped[str] = mapped_column(String(16))


class CredentialMember(Base):
    """A user or a group (exactly one) a credential is shared with, as user (use it without seeing it)
    or owner (manage it too)."""
    __tablename__ = "credential_members"
    __table_args__ = (
        CheckConstraint("(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
                        name="user_or_group"),
        UniqueConstraint("credential_id", "user_id", name="uq_credential_members_credential_id_user_id"),
        UniqueConstraint("credential_id", "group_id", name="uq_credential_members_credential_id_group_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    credential_id: Mapped[int] = mapped_column(ForeignKey("credentials.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), default=None, index=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="CASCADE"), default=None,
                                                 index=True)
    role: Mapped[str] = mapped_column(String(20))  # one of CREDENTIAL_ROLES
    added_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    added_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class OAuthToken(Base):
    """The tokens an OAuth2 credential got (plan 45), per environment: kept encrypted (SecretBox), refreshed when they
    run out; a credential deleted takes them along."""
    __tablename__ = "oauth_tokens"
    __table_args__ = (UniqueConstraint("credential_id", "environment", name="uq_oauth_tokens_credential_id_environment"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    credential_id: Mapped[int] = mapped_column(ForeignKey("credentials.id", ondelete="CASCADE"), index=True)
    environment: Mapped[str] = mapped_column(String(12))  # production | uat
    access_token: Mapped[str] = mapped_column(Text)  # encrypted
    refresh_token: Mapped[str | None] = mapped_column(Text, default=None)  # encrypted
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    connected_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    connected_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
