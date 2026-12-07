# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installed custom steps (plan 59): each version of a step as its file was checked (custom_steps.format). A step's
id and version are one content: a version is never installed again with another."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, utcnow


class CustomStep(Base):
    __tablename__ = "custom_steps"
    __table_args__ = (UniqueConstraint("step_id", "version", name="uq_custom_steps_step_id_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    step_id: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[str] = mapped_column(String(20))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    installed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    installed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
