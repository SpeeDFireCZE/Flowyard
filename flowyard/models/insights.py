# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sums of insights (design of runs, B8): one row a workflow and an hour (span "hour", the hour
in UTC) or, older than 90 days, a day (span "day", from the instance's midnight). The end of a run
adds to its row in the same transaction (flowyard.insights.record_end); the upkeep of runs never
changes them; they go with their workflow."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime

ROLLUP_SPANS = ("hour", "day")


class InsightsRollup(Base):
    __tablename__ = "insights_rollups"
    __table_args__ = (UniqueConstraint("workflow_id", "environment", "span", "bucket_start",
                                       name="uq_insights_rollups_workflow_id_environment_span_bucket_start"),
                      Index("ix_insights_rollups_bucket_start", "bucket_start"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workflow_id: Mapped[int] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"))
    # production | uat (plan 30: Insights by environment; the rows before it are production's)
    environment: Mapped[str] = mapped_column(String(12), default="production", server_default="production")
    span: Mapped[str] = mapped_column(String(4))
    bucket_start: Mapped[datetime] = mapped_column(UTCDateTime)
    # Production runs (a webhook, a schedule or On error in production) by how they ended ...
    succeeded: Mapped[int] = mapped_column(BigInteger, default=0)
    failed: Mapped[int] = mapped_column(BigInteger, default=0)
    canceled: Mapped[int] = mapped_column(BigInteger, default=0)
    # ... the time of the finished ones (succeeded and failed) together ...
    duration_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    # ... and every other run (UAT, by hand), one number.
    other_runs: Mapped[int] = mapped_column(BigInteger, default=0)
