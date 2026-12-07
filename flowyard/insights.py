# SPDX-License-Identifier: AGPL-3.0-or-later
"""Insights (design of runs, B8): the sums of the runs of the workflows one may see, by environment.

The end of a run adds it to the hour of its start in its environment (record_end, called by runs.queue._end in
the same transaction as the end): every run, by hand too, by how it ended (succeeded, failed, canceled) and with the
time of the finished ones (plan 30: the owner, 3. 12., chose Insights by environment; before it only production's
automatic runs counted and the others were one number, "other runs", which the old rows keep). A run that never
started adds nothing; a debug run counts nowhere.

compute() reads only these sums, of the workflows the viewer may see (workflows.readable_condition),
for a period (resolve_period): by hours up to 48 hours, else by days of the instance's time zone. An
hour row counts in the day its hour starts in (a zone with a half-hour offset splits no hour). The
upkeep merges the hours older than MERGE_AFTER into days (merge_old) and drops rows older than
KEEP_FOR; the upkeep of runs never touches them.

Periods, buckets and sorting adapted from the prototype (spike/flowyard_spike/insights.py, same
author); the sums, the time zone and the merge are new."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, false, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import instance_settings
from .db import savepoint
from .i18n_keys import N_
from .models import Execution, InsightsRollup, Project, Workflow
from .projects import known_id

COUNTS = ("succeeded", "failed", "canceled", "duration_ms", "other_runs")
BY_STATUS = {"success": "succeeded", "error": "failed", "canceled": "canceled"}
ENVIRONMENTS = ("production", "uat", "all")  # what the page and the API choose (plan 30)


def hour_of(moment: datetime) -> datetime:
    return moment.replace(minute=0, second=0, microsecond=0)


def add(db: Session, workflow_id: int, span: str, bucket_start: datetime, amounts: dict[str, int],
        environment: str = "production") -> None:
    """Add `amounts` to the row of the workflow and bucket: an UPDATE of the row, else an INSERT, and
    when another transaction inserted it meanwhile (a unique conflict) the UPDATE again."""
    key = (InsightsRollup.workflow_id == workflow_id, InsightsRollup.environment == environment,
           InsightsRollup.span == span, InsightsRollup.bucket_start == bucket_start)
    raised = {column: getattr(InsightsRollup, column) + amount for column, amount in amounts.items()}

    def raise_row() -> bool:
        return bool(db.execute(update(InsightsRollup).where(*key).values(raised)
                               .execution_options(synchronize_session=False)).rowcount)

    if raise_row():
        return
    try:
        with savepoint(db):
            db.add(InsightsRollup(workflow_id=workflow_id, environment=environment, span=span, bucket_start=bucket_start,
                                  **{column: amounts.get(column, 0) for column in COUNTS}))
            db.flush()
        return
    except IntegrityError:
        pass
    raise_row()


def record_end(db: Session, execution_id: int) -> None:
    """Add a run that just ended to its hour (see the module)."""
    run = db.execute(select(Execution.workflow_id, Execution.environment, Execution.status,
                            Execution.started_at, Execution.duration_ms, Execution.debug)
                     .where(Execution.id == execution_id)).one_or_none()
    if run is None or run.started_at is None or run.debug or run.status not in BY_STATUS:  # debug: plan 26
        return
    amounts: dict[str, Any] = {BY_STATUS[run.status]: 1}
    if run.status in ("success", "error"):
        amounts["duration_ms"] = run.duration_ms or 0
    add(db, run.workflow_id, "hour", hour_of(run.started_at), amounts,
        "production" if run.environment == "production" else "uat")


# -- periods ------------------------------------------------------------------------------------------
PRESETS = {"24h": ("hour", 24), "7d": ("day", 7), "30d": ("day", 30), "90d": ("day", 90), "1y": ("day", 365)}
DEFAULT_PERIOD = "7d"
HOURLY_UP_TO = timedelta(hours=48)
MAX_CUSTOM_DAYS = 731
MERGE_AFTER = timedelta(days=90)
KEEP_FOR = timedelta(days=731)

UNKNOWN_PERIOD = N_("Choose one of the periods.")
NOT_A_DATE = N_("Enter a date as YYYY-MM-DD.")
END_BEFORE_START = N_("The end must not be before the start.")
TOO_LONG = N_("A period may be at most {days} days.")


class InvalidPeriod(ValueError):
    """A period that does not hold: `field` (period, from, to) and its message key."""

    def __init__(self, field_name: str, message: str, values: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.field, self.message, self.values = field_name, message, values or {}


@dataclass(frozen=True)
class Period:
    preset: str  # a key of PRESETS or "custom"
    start: datetime  # UTC, inclusive
    end: datetime  # UTC, exclusive
    kind: str  # "hour" | "day"
    zone: ZoneInfo
    first_day: date  # the days it covers, in the zone
    last_day: date


def midnight(day: date, zone: ZoneInfo) -> datetime:
    """The start of a day of the zone, in UTC."""
    return datetime.combine(day, time(), tzinfo=zone).astimezone(UTC)


def _date(text: str | None, name: str) -> date:
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        raise InvalidPeriod(name, NOT_A_DATE) from None


def resolve_period(preset: str | None, start_text: str | None = None, end_text: str | None = None, *,
                   now: datetime, zone: ZoneInfo) -> Period:
    """A preset ending now (24 hours by hours, else whole days of the zone up to today), or a custom
    period of days (YYYY-MM-DD, both included; the end defaults to today), at most MAX_CUSTOM_DAYS."""
    preset = (preset or "").strip() or ("custom" if (start_text or end_text) else DEFAULT_PERIOD)
    now = now.astimezone(UTC)
    today = now.astimezone(zone).date()
    if preset in PRESETS:
        kind, count = PRESETS[preset]
        start = hour_of(now) - timedelta(hours=count - 1) if kind == "hour" \
            else midnight(today - timedelta(days=count - 1), zone)
        return Period(preset, start, now, kind, zone, start.astimezone(zone).date(), today)
    if preset != "custom":
        raise InvalidPeriod("period", UNKNOWN_PERIOD)
    first = _date(start_text, "from")
    last = _date(end_text, "to") if end_text and end_text.strip() else today
    if last < first:
        raise InvalidPeriod("to", END_BEFORE_START)
    if (last - first).days + 1 > MAX_CUSTOM_DAYS:
        raise InvalidPeriod("to", TOO_LONG, {"days": MAX_CUSTOM_DAYS})
    try:  # a day at the edge of the calendar has no midnight in UTC (review of plan 14, M1)
        start = midnight(first, zone)
    except OverflowError:
        raise InvalidPeriod("from", NOT_A_DATE) from None
    try:
        end = midnight(last + timedelta(days=1), zone)
    except OverflowError:
        raise InvalidPeriod("to", NOT_A_DATE) from None
    # By hours only while the hours are still hours: older than MERGE_AFTER they are days (M2).
    hourly = end - start <= HOURLY_UP_TO and start >= now - MERGE_AFTER
    return Period("custom", start, end, "hour" if hourly else "day", zone, first, last)


# -- the numbers ---------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Numbers:
    succeeded: int = 0
    failed: int = 0
    canceled: int = 0
    duration_ms: int = 0
    other_runs: int = 0
    time_saved_minutes: int = 0

    @property
    def runs(self) -> int:
        return self.succeeded + self.failed + self.canceled

    @property
    def finished(self) -> int:
        return self.succeeded + self.failed

    @property
    def failure_rate(self) -> float | None:
        return self.failed / self.finished if self.finished else None

    @property
    def average_ms(self) -> int | None:
        return round(self.duration_ms / self.finished) if self.finished else None

    def __add__(self, other: Numbers) -> Numbers:
        return Numbers(*(getattr(self, one.name) + getattr(other, one.name) for one in fields(self)))


@dataclass(frozen=True)
class WorkflowNumbers:
    workflow_id: int
    name: str
    name_key: str
    project_id: int
    numbers: Numbers


@dataclass(frozen=True)
class Bucket:
    start: datetime  # UTC
    day: date | None  # the day of the zone, for buckets of days
    succeeded: int = 0
    failed: int = 0


@dataclass(frozen=True)
class Insights:
    period: Period
    summary: Numbers
    buckets: list[Bucket] = field(default_factory=list)
    workflows: list[WorkflowNumbers] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return self.period.kind


SORTS = {"name": None, "runs": "runs", "failed": "failed", "failure_rate": "failure_rate",
         "average_ms": "average_ms", "time_saved": "time_saved_minutes", "other_runs": "other_runs"}
DEFAULT_SORT = "runs"


def _sorted(rows: list[WorkflowNumbers], sort: str, descending: bool) -> list[WorkflowNumbers]:
    attribute = SORTS.get(sort, SORTS[DEFAULT_SORT])
    if attribute is None:
        return sorted(rows, key=lambda row: (row.name_key, row.workflow_id), reverse=descending)
    known = [row for row in rows if getattr(row.numbers, attribute) is not None]
    unknown = [row for row in rows if getattr(row.numbers, attribute) is None]  # no finished run: last
    sign = -1 if descending else 1  # ties by name A to Z either way (review of plan 14, M6)
    return sorted(known, key=lambda row: (sign * getattr(row.numbers, attribute), row.name_key, row.workflow_id)) \
        + sorted(unknown, key=lambda row: (row.name_key, row.workflow_id))


def _visible(viewer: Any, project_id: int | None, workflow_id: int | None) -> Any:
    from .workflows import readable_condition  # workflows imports the runs, which import this

    chosen = project_id is not None or workflow_id is not None
    if any(given is not None and not known_id(given) for given in (project_id, workflow_id)):
        return select(Workflow.id).where(false())  # no row has such an id (review of plan 14, M1)
    query = select(Workflow.id).join(Project, Workflow.project_id == Project.id).where(
        readable_condition(viewer, include_others_personal=chosen))
    if project_id is not None:
        query = query.where(Workflow.project_id == project_id)
    if workflow_id is not None:
        query = query.where(Workflow.id == workflow_id)
    return query


def _buckets(period: Period) -> list[Bucket]:
    if period.kind == "hour":
        first = hour_of(period.start) + (timedelta(hours=1) if hour_of(period.start) < period.start else timedelta())
        return [Bucket(first + timedelta(hours=number), None)
                for number in range(int((period.end - first) / timedelta(hours=1)) + 1)
                if first + timedelta(hours=number) < period.end]
    days = (period.last_day - period.first_day).days + 1
    return [Bucket(midnight(period.first_day + timedelta(days=number), period.zone),
                   period.first_day + timedelta(days=number)) for number in range(days)]


def compute(db: Session, viewer: Any, period: Period, *, project_id: int | None = None,
            workflow_id: int | None = None, sort: str = DEFAULT_SORT, descending: bool = True,
            environment: str = "production") -> Insights:
    """The numbers of the period for the viewer in an environment ("all": both; see the module)."""
    conditions = (InsightsRollup.bucket_start >= period.start, InsightsRollup.bucket_start < period.end,
                  InsightsRollup.workflow_id.in_(_visible(viewer, project_id, workflow_id)),
                  *([] if environment == "all" else [InsightsRollup.environment == environment]))
    sums = [func.coalesce(func.sum(getattr(InsightsRollup, column)), 0) for column in COUNTS]
    per_workflow = {row[0]: [int(value) for value in row[1:]] for row in db.execute(
        select(InsightsRollup.workflow_id, *sums).where(*conditions).group_by(InsightsRollup.workflow_id))}
    named = db.execute(select(Workflow.id, Workflow.name, Workflow.name_key, Workflow.project_id,
                              Workflow.time_saved_minutes).where(Workflow.id.in_(list(per_workflow)))).all() \
        if per_workflow else []
    rows = []
    for workflow, name, name_key, project, minutes in named:
        succeeded, failed, canceled, duration, other = per_workflow[workflow]
        rows.append(WorkflowNumbers(workflow, name, name_key, project, Numbers(
            succeeded, failed, canceled, duration, other, succeeded * (minutes or 0))))
    summary = sum((row.numbers for row in rows), Numbers())
    buckets = _buckets(period)
    by_start: dict[Any, list[int]] = defaultdict(lambda: [0, 0])
    for bucket_start, succeeded, failed in db.execute(
            select(InsightsRollup.bucket_start, func.sum(InsightsRollup.succeeded), func.sum(InsightsRollup.failed))
            .where(*conditions).group_by(InsightsRollup.bucket_start)):
        key = bucket_start.astimezone(period.zone).date() if period.kind == "day" else hour_of(bucket_start)
        by_start[key][0] += int(succeeded or 0)
        by_start[key][1] += int(failed or 0)
    filled = [Bucket(bucket.start, bucket.day, *by_start.get(bucket.day if period.kind == "day" else bucket.start,
                                                              (0, 0))) for bucket in buckets]
    return Insights(period, summary, filled, _sorted(rows, sort, descending))


# -- the upkeep ----------------------------------------------------------------------------------------
def merge_old(database: Any, now: datetime) -> int:
    """Drop the rows older than KEEP_FOR, and merge the hours older than MERGE_AFTER into days of the
    instance's time zone, a day at a time, each in its own transaction: the hours of the day are
    deleted and their sums read in one statement (DELETE ... RETURNING), so an hour that changes
    meanwhile is never lost or doubled. How many rows went."""
    with database.session() as db:
        gone = db.execute(delete(InsightsRollup).where(InsightsRollup.bucket_start < now - KEEP_FOR)
                          .execution_options(synchronize_session=False)).rowcount or 0
    cutoff = now - MERGE_AFTER
    while True:
        with database.session() as db:
            oldest = db.scalar(select(func.min(InsightsRollup.bucket_start))
                               .where(InsightsRollup.span == "hour", InsightsRollup.bucket_start < cutoff))
            if oldest is None:
                return gone
            zone = instance_settings.time_zone(db)
            day = oldest.astimezone(zone).date()
            day_start = midnight(day, zone)
            taken = db.execute(delete(InsightsRollup).where(
                InsightsRollup.span == "hour", InsightsRollup.bucket_start >= day_start,
                InsightsRollup.bucket_start < min(midnight(day + timedelta(days=1), zone), cutoff))
                .returning(InsightsRollup.workflow_id, InsightsRollup.environment,
                           *(getattr(InsightsRollup, column) for column in COUNTS))).all()
            merged: dict[tuple[int, str], dict[str, int]] = defaultdict(lambda: dict.fromkeys(COUNTS, 0))
            for workflow_id, environment, *values in taken:  # a day of each environment (plan 30)
                for column, value in zip(COUNTS, values, strict=True):
                    merged[(workflow_id, environment)][column] += int(value or 0)
            for (workflow_id, environment), amounts in merged.items():
                add(db, workflow_id, "day", day_start, amounts, environment)
            gone += len(taken)
