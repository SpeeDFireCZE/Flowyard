# SPDX-License-Identifier: AGPL-3.0-or-later
"""The instance's maintenance tasks (plan 30, Task 5): one row a task, its lease (one at a time across processes) and
how its last run ended."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, utcnow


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
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
