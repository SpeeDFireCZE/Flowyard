# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drafts of custom steps (plan 60): a step being made in Flowyard, its file's content as it is typed (checked only
when it is installed), its revision (a save on an older one is refused), its author and the installed version it
came from."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, utcnow


class CustomStepDraft(Base):
    __tablename__ = "custom_step_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    from_version: Mapped[str | None] = mapped_column(String(20), default=None)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None,
                                                   index=True)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
