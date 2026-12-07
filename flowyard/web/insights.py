# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page Insights (design of runs, B8): the numbers of production runs of the workflows the
viewer may see, for a period (flowyard.insights), with a filter of a project; the summary, the chart
drawn on the server (web/chart.py) with its numbers as a table, and a table per workflow sorted by
any column. Filters are a GET form, so the page works without JavaScript; a period that does not
hold stands at its field (422) and the default period is shown meanwhile."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import i18n, insights, instance_settings, projects, workflows
from ..i18n_keys import N_
from ..models import Project, User, utcnow
from . import chart
from .base import get_db, render, require_user
from .forms import Problem
from .overview import number, project_options
from .runs import duration

router = APIRouter()

PERIODS = (("24h", N_("Last 24 hours")), ("7d", N_("Last 7 days")), ("30d", N_("Last 30 days")),
           ("90d", N_("Last 90 days")), ("1y", N_("Last year")), ("custom", N_("Chosen days")))
COLUMNS = (("name", N_("Workflow")), ("runs", N_("Runs")), ("failed", N_("Failed#count")),
           ("failure_rate", N_("Failure rate")), ("average_ms", N_("Average time")),
           ("time_saved", N_("Time saved")), ("other_runs", N_("Other runs")))
NO_RUNS = N_("No runs in this period.")


def percent(rate: float | None) -> str:
    if rate is None:
        return "–"
    if 0 < rate < 0.01:
        return "< 1 %"
    if 0.99 < rate < 1:
        return "> 99 %"  # not 100 % while one run succeeded (review of plan 14, M6)
    return f"{round(rate * 100)} %"


def minutes_text(minutes: int) -> str:
    if minutes < 60:
        return i18n.translate_with(N_("{minutes} min"), None, minutes=minutes)
    return i18n.translate_with(N_("{hours} h {minutes} min"), None, hours=minutes // 60, minutes=minutes % 60)


def numbers_view(numbers: insights.Numbers) -> dict[str, Any]:
    return {"runs": numbers.runs, "failed": numbers.failed, "failure_rate": percent(numbers.failure_rate),
            "average": duration(numbers.average_ms) or "–", "time_saved": minutes_text(numbers.time_saved_minutes),
            "other_runs": numbers.other_runs}


def chosen_period(db: Session, period: str, start: str, end: str) -> tuple[insights.Period, list[Problem]]:
    """The period asked for, or the default one and the problem of the one asked for."""
    zone = instance_settings.time_zone(db)
    try:
        return insights.resolve_period(period or None, start or None, end or None, now=utcnow(), zone=zone), []
    except insights.InvalidPeriod as refused:
        return (insights.resolve_period(None, now=utcnow(), zone=zone),
                [Problem(refused.message, field=refused.field, values=refused.values)])



def _workflow_options(db: Session, user: Any, one: Any) -> list[tuple[str, str]]:
    """The workflows to choose, and the one chosen even when the list leaves it out (past its limit, or in another's
    personal project an admin opened; review of 3. 12., 14): the filter stays when the page is shown again."""
    options = [(str(id_), f"{projects.label(project, user)} · {name}") for id_, name, project in workflows.choices(db, user)]
    if one is not None and str(one.id) not in {value for value, _label in options}:
        options.insert(0, (str(one.id), f"{projects.label(db.get(Project, one.project_id), user)} · {one.name}"))
    return options

@router.get("/insights")
def insights_page(request: Request, period: str = "", start: str = Query("", alias="from"),
                  end: str = Query("", alias="to"), project: str = "", workflow: str = "", environment: str = "",
                  sort: str = insights.DEFAULT_SORT,
                  order: str = "", user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    the_period, problems = chosen_period(db, period, start, end)
    project_id = number(project)
    workflow_id = number(workflow)
    try:  # the workflow of the filter, named only to one who sees it
        one = workflows.get_visible(db, user, workflow_id) if workflow_id is not None else None
    except projects.NotFound:
        one = None
    sort = sort if sort in insights.SORTS else insights.DEFAULT_SORT
    descending = order != "asc" if order in ("asc", "desc") else sort != "name"
    environment = environment if environment in insights.ENVIRONMENTS else "production"  # plan 30
    found = insights.compute(db, user, the_period, project_id=project_id, workflow_id=workflow_id, sort=sort,
                             descending=descending, environment=environment)
    labels = {project.id: projects.label(project, user) for project in db.scalars(
        select(Project).where(Project.id.in_({row.project_id for row in found.workflows})))} if found.workflows else {}
    # The dates count only with chosen days: with a preset they are not shown back as if they did
    # (review of plan 14, I2); a refused period shows what was typed.
    custom = (period or the_period.preset) == "custom"
    typed = {"period": period or the_period.preset, "from": start if custom or problems else "",
             "to": end if custom or problems else "", "project": project, "environment": environment,
             "workflow": str(one.id) if one is not None else ""}

    def address(**changes: str) -> str:
        query = {key: value for key, value in {**typed, "sort": sort, "order": "desc" if descending else "asc",
                                                **changes}.items() if value}
        return "/insights?" + urlencode(query)

    # "Other runs": only the sums from before Insights had environments (plan 30) hold any
    older = found.summary.other_runs > 0
    columns = []
    for key, label in COLUMNS if older else COLUMNS[:-1]:
        current = key == sort
        flipped = ("asc" if descending else "desc") if current else ("asc" if key == "name" else "desc")
        columns.append({"key": key, "label": label, "href": address(sort=key, order=flipped),
                        "sort": ("descending" if descending else "ascending") if current else None})
    return render(request, "insights.html", {
        "section": "insights", "problems": problems, "typed": typed,
        "periods": [(key, i18n.translate(label)) for key, label in PERIODS],
        "project_options": project_options(projects.visible_projects(db, user), user),
        "workflow_options": _workflow_options(db, user, one),
        "zone": str(the_period.zone), "kind": the_period.kind, "found": found,
        "older": older, "summary": numbers_view(found.summary), "chart": chart.bar_chart(found.buckets, the_period.kind, the_period.zone),
        "chart_rows": [(chart.when(bucket, the_period.kind, the_period.zone), bucket.succeeded, bucket.failed)
                       for bucket in found.buckets],
        "rows": [{"id": row.workflow_id, "name": row.name, "project": labels.get(row.project_id, ""),
                  **numbers_view(row.numbers)} for row in found.workflows],
        "columns": columns, "no_runs": NO_RUNS,
        "counted": f"{the_period.first_day:%Y-%m-%d} – {the_period.last_day:%Y-%m-%d}",
        "dates_ignored": bool((start or end) and not custom and not problems),
    }, 422 if problems else 200)
