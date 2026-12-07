# SPDX-License-Identifier: AGPL-3.0-or-later
"""GET /api/v1/insights (design of runs, B8): the numbers of insights of the workflows the caller
may see, for a key with insights:read or a signed-in session; the same query as the page (period,
from, to, project, workflow, sort, order). A period that does not hold is 422 with its field."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ... import insights, instance_settings
from ...models import utcnow
from ...principals import Viewer
from ...projects import FieldProblem, Invalid
from ..base import get_db, require_principal

router = APIRouter(prefix="/api/v1")


def numbers_json(numbers: insights.Numbers) -> dict[str, Any]:
    return {"runs": numbers.runs, "succeeded": numbers.succeeded, "failed": numbers.failed,
            "canceled": numbers.canceled, "failure_rate": numbers.failure_rate, "average_ms": numbers.average_ms,
            "time_saved_minutes": numbers.time_saved_minutes, "other_runs": numbers.other_runs}


@router.get("/insights")
def read_insights(period: str | None = None, start: str | None = Query(None, alias="from"),
                  end: str | None = Query(None, alias="to"), project: int | None = None, workflow: int | None = None,
                  environment: Literal["production", "uat", "all"] = "production",  # plan 30
                  sort: str = insights.DEFAULT_SORT, order: str | None = None,
                  viewer: Viewer = Depends(require_principal("insights:read")),
                  db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        the_period = insights.resolve_period(period, start, end, now=utcnow(), zone=instance_settings.time_zone(db))
    except insights.InvalidPeriod as refused:
        raise Invalid([FieldProblem(refused.field, refused.message, refused.values)]) from None
    sort = sort if sort in insights.SORTS else insights.DEFAULT_SORT
    descending = order != "asc" if order in ("asc", "desc") else sort != "name"
    found = insights.compute(db, viewer, the_period, project_id=project, workflow_id=workflow, sort=sort,
                             descending=descending, environment=environment)
    return {"period": {"preset": the_period.preset, "start": the_period.start.isoformat(),
                       "end": the_period.end.isoformat(), "first_day": the_period.first_day.isoformat(),
                       "last_day": the_period.last_day.isoformat()},
            "zone": str(the_period.zone), "kind": the_period.kind, "summary": numbers_json(found.summary),
            "buckets": [{"start": bucket.start.isoformat(), "day": bucket.day.isoformat() if bucket.day else None,
                         "succeeded": bucket.succeeded, "failed": bucket.failed} for bucket in found.buckets],
            "workflows": [{"workflow": {"id": row.workflow_id, "name": row.name}, "project_id": row.project_id,
                           **numbers_json(row.numbers)} for row in found.workflows]}
