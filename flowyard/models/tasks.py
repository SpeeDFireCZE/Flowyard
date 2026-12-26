# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the instance does by itself: its maintenance tasks (plan 30, Task 5), one row a task with its lease (one at a
time across processes) and how its last run ended; what it tells of; and how far its logs were sent on."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import JSON, Base, UTCDateTime, utcnow


class MaintenanceTask(Base):
    __tablename__ = "maintenance_tasks"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)  # its slots count from then
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    lease_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(12), nullable=True)  # ok | failed
    message: Mapped[str | None] = mapped_column(Text, nullable=True)  # an English text key ...
    message_values: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # ... and its values


class NotificationState(Base):
    """Whether one of the instance's own troubles is on now (plan 31: a secret store, a sign-in, the mail server, a
    mailbox, a task), changed by a conditional UPDATE: a notification goes out only when it changes, once across
    processes."""
    __tablename__ = "notification_states"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)  # store:<id>, signin:…, mail, mail:…, task:…
    failing: Mapped[bool] = mapped_column(Boolean, default=False)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)  # since when it works, or failed last
    # it works again, too soon after its last failure to be told: [the event, its values]
    waits: Mapped[list[Any] | None] = mapped_column(JSON(none_as_null=True), default=None)


class LogFeed(Base):
    """How far a log that is kept in the database (the API's, the audit) was sent on (logship/rows.py; plan 85): there since
    it is sent on, with its lease (one server at a time) and how the last try ended."""
    __tablename__ = "log_feeds"

    name: Mapped[str] = mapped_column(String(10), primary_key=True)  # api, audit
    since: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)  # what was there before is not sent
    after_id: Mapped[int] = mapped_column(Integer, default=0)  # every row up to this number went, but for ...
    left: Mapped[list[int]] = mapped_column(JSON, default=list)  # ... these: refused for now, or not written yet when passed
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    lease_by: Mapped[str | None] = mapped_column(String(80), default=None)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, default=None)
    refused: Mapped[int] = mapped_column(BigInteger, default=0)  # by the target, for good
    error: Mapped[list[Any] | None] = mapped_column(JSON(none_as_null=True), default=None)  # [a text key, its values]
