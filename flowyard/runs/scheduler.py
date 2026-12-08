# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scheduler of the step Schedule (design of runs, B3).

A schedule runs in production while production is on, and in UAT only while UAT and Schedule in UAT
are on. Each one has a state (ScheduleState): when it runs next, and its signature (the schedule, its
version, its environment and the time zone): a change starts counting again from now. A tick first
syncs the states with the workflows, then takes each slot that is due with
UPDATE ... WHERE next_run_at = the time it saw and queues its run in the same transaction, so two
servers never run one slot twice and a slot taken is never lost. Slots missed while nothing ran
give one run, and the next slot is counted from now; on time it is counted from the slot. A run by
hand moves nothing. A schedule that fails (a stored value no check saw) is left out with a warning,
and the others run (review of plan 13, M5); only the workflows switched on are read.

Next slots: every N minutes or hours from now; or at HH:MM on chosen days, in the instance's time
zone (a summer-time change moves the slot with the clock of the zone); or by a cron (flowyard/cron.py, plan 63)."""
# Adapted from the prototype (spike/flowyard_spike/scheduler.py, same author): the claim of a slot
# and one run for missed slots; the slot and its run in one transaction, environments, days and the
# time zone are new.
from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .. import cron, instance_settings, maintenance, nodes
from ..db import savepoint
from ..nodes.base import uat_too
from ..models import ScheduleState, Workflow, WorkflowVersion, utcnow
from ..nodes.steps import DAYS
from . import approvals
from .start import QueueFull, WorkflowGone, queue_run, switched_on

log = logging.getLogger("flowyard.runs")

PRESETS = {"every_day": set(range(7)), "weekdays": {0, 1, 2, 3, 4}, "weekend": {5, 6}}
POLL_SECONDS = 15.0


def days_of(params: dict[str, Any]) -> set[int]:
    """The weekdays of a schedule at a time (0 = Monday)."""
    chosen = params.get("days") or "every_day"
    if chosen != "custom":
        return PRESETS.get(chosen, PRESETS["every_day"])
    return {DAYS.index(day.strip().lower()) for day in str(params.get("custom_days") or "").split(",")
            if day.strip().lower() in DAYS} or PRESETS["every_day"]


def next_slot(params: dict[str, Any], after: datetime, zone: ZoneInfo) -> datetime:
    """The first slot of the schedule after `after` (an aware time), in UTC."""
    if params.get("mode") == "cron":
        return cron.next_after(cron.parse(params.get("cron") or ""), after, zone)
    if (params.get("mode") or "every") == "every":
        every = float(params.get("every") or 15)
        return after + (timedelta(hours=every) if params.get("unit") == "hours" else timedelta(minutes=every))
    hours, minutes = (int(part) for part in str(params.get("at") or "08:00").strip().split(":"))
    days, local = days_of(params), after.astimezone(zone)
    for offset in range(8):
        day = local.date() + timedelta(days=offset)
        slot = datetime.combine(day, time(hours, minutes), tzinfo=zone).astimezone(UTC)
        if slot > after and day.weekday() in days:
            return slot
    raise ValueError("no slot within a week")  # days_of never gives an empty set


def _params(node: dict[str, Any]) -> dict[str, Any]:
    return nodes.REGISTRY["scheduleTrigger"].merged_params(node.get("params"))


def _signature(node: dict[str, Any], version_id: int, environment: str, zone: ZoneInfo) -> str:
    params = _params(node)
    params.pop("uat_too", None)  # where it runs, not when: never counts a schedule again (review of plan 28b, I1)
    text = json.dumps([params, version_id, environment, str(zone)], sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _wanted(db: Session, zone: ZoneInfo, now: datetime) -> dict[tuple[int, str, str],
                                                              tuple[str, dict[str, Any], WorkflowVersion]]:
    """(workflow, step, environment) -> (signature, the step, its version) of every schedule that runs."""
    found = {}
    for workflow, environment, version in switched_on(db):
        for node in version.definition.get("nodes", []):
            if node.get("type") != "scheduleTrigger" or not uat_too(node, environment):
                continue
            try:
                next_slot(_params(node), now, zone)
            except Exception:  # noqa: BLE001 - this one is left out, the others run
                log.warning("the schedule %s of workflow %s cannot be counted", node.get("id"), workflow.id,
                            exc_info=True)
                continue
            found[(workflow.id, node["id"], environment)] = (
                _signature(node, version.id, environment, zone), node, version)
    return found


def sync(db: Session, now: datetime, zone: ZoneInfo) -> dict[tuple[int, str, str], Any]:
    """The states as the workflows want them: new ones counted from now, changed ones counted again,
    those no longer wanted gone."""
    wanted = _wanted(db, zone, now)
    states = {(state.workflow_id, state.node_id, state.environment): state for state in db.scalars(select(ScheduleState))}
    for key, state in states.items():
        if key not in wanted:
            db.execute(delete(ScheduleState).where(ScheduleState.id == state.id))
    for key, (signature, node, _version) in wanted.items():
        state = states.get(key)
        if state is None:
            db.add(ScheduleState(workflow_id=key[0], node_id=key[1], environment=key[2], signature=signature,
                                 next_run_at=next_slot(_params(node), now, zone)))
        elif state.signature != signature:
            db.execute(update(ScheduleState).where(ScheduleState.id == state.id, ScheduleState.signature == state.signature)
                       .values(signature=signature, next_run_at=next_slot(_params(node), now, zone)))
    db.flush()
    return wanted


def tick(db: Session, now: datetime) -> list[int]:
    """Sync, then take the due slots and queue their runs; the ids of the runs queued. The caller's
    transaction holds each slot with its run."""
    if maintenance.on():  # the database moves (plan 48): nothing is queued
        return []
    zone = instance_settings.time_zone(db)
    wanted = sync(db, now, zone)
    queued = []
    due = db.execute(select(ScheduleState.id, ScheduleState.workflow_id, ScheduleState.node_id,
                            ScheduleState.environment, ScheduleState.next_run_at)
                     .where(ScheduleState.next_run_at <= now).order_by(ScheduleState.next_run_at)).all()
    for state_id, workflow_id, node_id, environment, seen in due:
        found = wanted.get((workflow_id, node_id, environment))
        if found is None:
            continue
        _signature_, node, version = found
        params = _params(node)
        following = next_slot(params, seen, zone)  # on time: from the slot (review of plan 13, M5)
        if following <= now:  # slots were missed: one run, the next counted from now
            following = next_slot(params, now, zone)
        taken = db.execute(update(ScheduleState).where(ScheduleState.id == state_id, ScheduleState.next_run_at == seen)
                           .values(next_run_at=following)
                           .execution_options(synchronize_session=False)).rowcount
        if not taken:  # another scheduler took this slot
            continue
        item = {"json": {"scheduled_at": seen.astimezone(UTC).isoformat(), "fired_at": now.astimezone(UTC).isoformat()}}
        try:
            with savepoint(db):  # a run that fails to be queued undoes only itself; the slot stays taken
                execution = queue_run(db, db.get(Workflow, workflow_id), environment=environment, start_node=node,
                                      definition=version.definition, version_number=version.number, items=[item],
                                      while_on=True)
        except QueueFull:
            log.warning("a scheduled run of workflow %s was left out: too many of its runs wait", workflow_id)
            continue
        except WorkflowGone:  # switched off or to the trash since the sync
            continue
        except Exception:  # noqa: BLE001 - the other schedules run
            log.warning("a scheduled run of workflow %s could not be queued", workflow_id, exc_info=True)
            continue
        queued.append(execution.id)
    try:  # the requests of Approval past their validity or their reminder's time wake their runs (plan 35)
        with savepoint(db):
            queued += approvals.due(db, now)
    except Exception:  # noqa: BLE001 - the next tick tries again
        log.warning("the requests of Approval due now could not be looked at", exc_info=True)
    return queued


class Scheduler:
    """The thread of the server that ticks every POLL_SECONDS (each tick one transaction)."""

    def __init__(self, database: Any, wake: Any = None, poll: float = POLL_SECONDS) -> None:
        self.database, self.wake, self.poll = database, wake, poll
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="flowyard-scheduler", daemon=True)

    def _loop(self) -> None:
        while not self.stopped.wait(self.poll):
            try:
                with self.database.session() as db:
                    queued = tick(db, utcnow())
                if queued and self.wake is not None:
                    self.wake()
            except Exception:  # noqa: BLE001 - the next tick tries again
                log.warning("the scheduler's tick failed", exc_info=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(10)
