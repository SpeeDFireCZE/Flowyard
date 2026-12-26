# SPDX-License-Identifier: AGPL-3.0-or-later
"""The logs sent on, and where a person is signed in (plans 85 and 86)

- log_feeds: how far the log of the API and the audit were sent on.
- audit_events and api_requests on SQLite: a number is never given twice. What was sent is known by it, and with every older
  request gone the next one would begin at 1 again.
- user_sessions: when it was seen last and in which browser, in columns that may be empty: a development version of 0056 took
  all four of them away.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-26 10:00:00.000000
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0057'
down_revision = '0056'
branch_labels = None
depends_on = None

SESSION = (("created_at", UTCDateTime()), ("seen_at", UTCDateTime()), ("ip", sa.String(64)), ("agent", sa.String(300)))


def _sessions_seen() -> None:
    there = {one["name"] for one in sa.inspect(op.get_bind()).get_columns("user_sessions")}
    if "last_seen_at" not in there:
        with op.batch_alter_table("user_sessions") as batch:
            for name, kind in SESSION:
                batch.add_column(sa.Column(name, kind, nullable=True))
        return
    op.execute("UPDATE user_sessions SET user_agent = substr(user_agent, 1, 300)")
    with op.batch_alter_table("user_sessions") as batch:
        batch.alter_column("created_at", existing_type=sa.DateTime(timezone=True), nullable=True)
        batch.alter_column("last_seen_at", new_column_name="seen_at", existing_type=sa.DateTime(timezone=True), nullable=True)
        batch.alter_column("user_agent", new_column_name="agent", existing_type=sa.String(500), type_=sa.String(300))


def _number_once(once: bool) -> None:
    """SQLite's tables made again with AUTOINCREMENT, or without it; PostgreSQL's sequences never go back."""
    if op.get_bind().dialect.name == "sqlite":
        for table in ("audit_events", "api_requests"):
            with op.batch_alter_table(table, recreate="always", table_kwargs={"sqlite_autoincrement": once}):
                pass


def upgrade() -> None:
    op.create_table(
        "log_feeds",
        sa.Column("name", sa.String(10), nullable=False),
        sa.Column("since", UTCDateTime(), nullable=False),
        sa.Column("after_id", sa.Integer(), nullable=False),
        sa.Column("left", sa.JSON(), nullable=False),
        sa.Column("lease_until", UTCDateTime(), nullable=True),
        sa.Column("lease_by", sa.String(80), nullable=True),
        sa.Column("sent_at", UTCDateTime(), nullable=True),
        sa.Column("refused", sa.BigInteger(), nullable=False),
        sa.Column("error", sa.JSON(none_as_null=True), nullable=True),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_log_feeds")))
    _number_once(True)
    _sessions_seen()


def downgrade() -> None:
    op.execute("UPDATE user_sessions SET created_at = coalesce(created_at, expires_at), seen_at = coalesce(seen_at, expires_at)")
    with op.batch_alter_table("user_sessions") as batch:
        batch.alter_column("created_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        batch.alter_column("seen_at", new_column_name="last_seen_at", existing_type=sa.DateTime(timezone=True), nullable=False)
        batch.alter_column("agent", new_column_name="user_agent", existing_type=sa.String(300), type_=sa.String(500))
    _number_once(False)
    op.drop_table("log_feeds")
