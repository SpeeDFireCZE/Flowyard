# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting a run by hand and reading runs (design of runs, B3, B7). Who sees a workflow sees its
runs, their steps, data and files (viewer and up, 6.5 of design 0.1); a runner and up starts and
cancels them; for anybody else a run does not exist (NotFound), also when its workflow is in the
trash."""
from __future__ import annotations

import dataclasses
import json
import math
from typing import Any

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session, defer

from .. import audit, definitions, i18n, nodes, roles, step_versions, workflows
from ..engine import StepFailed, packages, walk
from ..engine import items as item_tools
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, RunFile, User, Workflow, utcnow
from ..principals import Viewer
from ..projects import FieldProblem, Invalid, NotFound, by_id
from ..text_keys import has_control_characters
from ..nodes.services import mailitem
from . import chats, mailboxes, queue
from .start import QueueFull, WorkflowGone, queue_run
from .taken import taken

PAGE_SIZE = 50
UAT_FIRST = N_("Save it to UAT first.")
# Run in production from the workflow's page (plan 28; the owner, 30. 11.): its saved version only, while on
PRODUCTION_SAVED_ONLY = N_("Production runs its saved version only.")
PRODUCTION_OFF = N_("Production is off: turn it on first.")
PRODUCTION_BY_ADDRESS = N_("Runs when its production address is called.")
PRODUCTION_CHANGED = N_("Production has another version since: run it again.")
PRODUCTION_BY_ITS_START = N_("In production this start runs only when it happens.")
# The starts a person runs in production by hand (review of plan 28): the others happen by themselves, and a
# made-up item (an example error, an empty call) must never reach production's credentials.
HAND_STARTS = ("manualTrigger", "scheduleTrigger")
CHOOSE_TRIGGER = N_("Choose the trigger to start with: {names}.")
NOT_A_TRIGGER = N_("This step does not start the workflow.")
CHOOSE_THE_STEP = N_("Choose the step to run up to.")  # up to a step without it (plan 26)
NOTHING_BEFORE = N_("Nothing runs before the start.")
WAITS_FOR_A_CALL = N_("A Webhook start waits for a call of its test address.")
RUN_ENDED = N_("The run had already ended.")
NOT_YOURS_TO_SEE = N_("a workflow you do not see")  # in place of its name: The workflow “…” failed
QUEUE_FULL = N_("Too many runs of this workflow wait already. Try again in a while.")


@dataclasses.dataclass
class Page:
    workflow: Workflow
    items: list[Execution]
    total: int
    page: int
    pages: int


class Errors:
    """The errors of runs and steps in the reader's language. A workflow a run called is named only to one who sees it, as
    it is to the person the run acts for (runs/calls.py; audit of 24. 12.: everybody who saw the caller read its name)."""

    def __init__(self, db: Session, viewer: Viewer) -> None:
        self.db, self.viewer = db, viewer
        self.seen: dict[int, bool] = {}

    def sees(self, workflow_id: int) -> bool:
        if workflow_id not in self.seen:
            try:
                workflows.get_visible(self.db, self.viewer, workflow_id)
                self.seen[workflow_id] = True
            except NotFound:
                self.seen[workflow_id] = False
        return self.seen[workflow_id]

    def text(self, message: str | None, values: dict[str, Any] | None) -> str | None:
        if not message:
            return None
        values = values or {}
        if isinstance(values.get("workflow"), int) and "name" in values and not self.sees(values["workflow"]):
            values = {**values, "name": i18n.translate(NOT_YOURS_TO_SEE)}
        return i18n.translate_with(message, None, **values)

    def console(self, lines: list[Any] | None) -> list[str]:
        """A step's console: the lines its code wrote as they are, the step's own sentences as text()."""
        return [one if isinstance(one, str) else self.text(one["message"], one["values"]) for one in lines or []]


def triggers_of(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps a run of the definition can start with."""
    return [node for node in definition.get("nodes", [])
            if (step := nodes.REGISTRY.get(node.get("type"))) is not None and step.is_trigger()]


def _start_node(definition: dict[str, Any], start_node_id: str | None) -> dict[str, Any]:
    triggers = triggers_of(definition)
    if start_node_id is not None:
        found = next((node for node in triggers if node["id"] == start_node_id), None)
        if found is None:
            raise Invalid([FieldProblem("start_node_id", NOT_A_TRIGGER)])
        return found
    if not triggers:
        raise Invalid([FieldProblem(None, definitions.NO_TRIGGER)])
    if len(triggers) > 1:
        raise Invalid([FieldProblem("start_node_id", CHOOSE_TRIGGER,
                                    {"names": ", ".join(node["name"] for node in triggers)})])
    return triggers[0]


def check_content(definition: Any) -> None:
    """What Save to UAT refuses, a run of the editor's content refuses too: the shape, ids, names, the values and sizes of
    the settings, connections and circles (review of plan 12, I2, M5)."""
    errors, _warnings = definitions.check(definition, full=False)
    if errors:
        raise Invalid([FieldProblem(f"definition.{problem.node_id}" if problem.node_id else "definition",
                                    problem.message, problem.values) for problem in errors])


def check_stop_before(start_id: str, stop_at: str | None, stop_before: bool) -> None:
    """Up to a step without it needs the step, and one after the start (plan 26)."""
    if stop_before and stop_at is None:
        raise Invalid([FieldProblem("stop_before", CHOOSE_THE_STEP)])
    if stop_before and stop_at == start_id:
        raise Invalid([FieldProblem("stop_before", NOTHING_BEFORE)])


def check_stop_at(definition: dict[str, Any], start_id: str, stop_at: str | None) -> None:
    """A run to a step needs a step of the definition that the start reaches (the walk's own idea of it, on the steps
    as it has them: a step of a package through a Run package that calls it)."""
    definition = step_versions.upgrade(definition)
    if walk.members_of(definition, start_id, packages.through(definition, start_id, stop_at)[0]) is None:
        raise Invalid([FieldProblem("stop_at", walk.NOT_REACHED)])


PINS_EDITOR_ONLY = N_("Pinned data go with the editor's content only.")
BAD_PINS = N_("The pinned data do not fit the steps: {detail}")
MAX_PINNED = 8 * 2**20  # characters of the pins of one run, as JSON


def _pins(definition: dict[str, Any], pinned: Any) -> dict[str, dict[str, Any]]:
    """The reuse of the pinned steps ({step: {output: items}}): steps of the content, items as items; Invalid when not.
    Only the outputs a step has now are taken, its error too while it sends failed items there: a pin of a case
    removed or of Other turned off would block every run of the editor until Unpin (review of plans 74-75, I2)."""
    def refused(detail: str) -> Invalid:
        return Invalid([FieldProblem("pinned", BAD_PINS, {"detail": detail})])

    if not isinstance(pinned, dict) or len(json.dumps(pinned, default=str)) > MAX_PINNED:
        raise refused("not an object of at most 8 MB")
    by_id = {node.get("id"): node for node in definition.get("nodes", [])}
    found: dict[str, dict[str, Any]] = {}
    for node_id, outputs in pinned.items():
        step = nodes.REGISTRY.get((by_id.get(node_id) or {}).get("type"))
        if step is None:
            raise refused(f"no step {str(node_id)[:64]}")
        if not isinstance(outputs, dict) or not all(isinstance(items, list) for items in outputs.values()):
            raise refused(f"the outputs of {by_id[node_id].get('name')}")
        has = step.outputs_with(by_id[node_id])
        try:
            checked = {name: [item_tools.checked(item) for item in items] for name, items in outputs.items()
                       if name in has}
        except StepFailed:
            raise refused(f"the items of {by_id[node_id].get('name')}") from None
        found[node_id] = {"outputs": checked, "input": [], "times": 0}  # not of the last run (runs/taken.py)
    return found


def leading_only_to(definition: dict[str, Any], pinned: set[str], runs: set[str]) -> set[str]:
    """The steps, not pinned, whose every connection out goes to a pinned step or to another of these (plan 30):
    they need not run; a step with no way out, one way to a step that runs, or one of `runs` (the step a run to a
    step stops at: review I2) runs."""
    outs: dict[str, set[str]] = {}
    for edge in definition.get("edges", []):
        if not edge.get("disabled"):
            outs.setdefault(edge["from"], set()).add(edge["to"])
    skipped: set[str] = set()
    while more := {one for one, after in outs.items() if one not in pinned | skipped | runs and after <= pinned | skipped}:
        skipped |= more
    return skipped


def start_by_hand(db: Session, actor: User, workflow_id: int, *, definition: dict[str, Any] | None = None,
                  start_node_id: str | None = None, stop_at: str | None = None, reuse_run: int | None = None,
                  stop_before: bool = False, environment: str = "uat", ip: str | None = None,
                  box: Any = None, files: Any = None, pinned: dict[str, Any] | None = None) -> Execution:
    """Queue a run in UAT (M22): of the editor's content (`definition`, even unsaved), else of the
    UAT version. With several triggers, `start_node_id` says which one starts it. `stop_at`: a run to
    that step only, taking from the run `reuse_run` the data of the steps before it that did not change
    (plan 19). A Webhook start with nothing to take waits for a call, never runs a made-up one.
    `environment` "production": the production version as a run in production, while production is on
    (plan 28), never content, a step to stop at or data taken from a run."""
    definition = step_versions.upgrade(definition)  # an editor of before sends steps of version 1 (plan 66)
    workflow = workflows.get_visible(db, actor, workflow_id)
    role = roles.require_workflow(db, actor, workflow, "runner")
    if environment == "production":
        if definition is not None or stop_at or reuse_run is not None or stop_before or pinned:
            raise Invalid([FieldProblem(None, PRODUCTION_SAVED_ONLY)])
        return _start_production(db, actor, workflow, start_node_id, ip)
    if definition is not None and not roles.at_least(role, "editor"):
        definition = None  # one who may not edit runs the UAT version, never content of their own (plan 21)
    if pinned and definition is None:  # pins are the editor's, with its content (plan 30)
        raise Invalid([FieldProblem("pinned", PINS_EDITOR_ONLY)])
    if definition is None:
        if workflow.uat_version is None:
            raise Invalid([FieldProblem(None, UAT_FIRST)])
        definition, number = workflow.uat_version.definition, workflow.uat_version.number
    else:
        check_content(definition)
        number = None
    start = _start_node(definition, start_node_id)
    check_stop_before(start["id"], stop_at, stop_before)
    check_stop_at(definition, start["id"], stop_at)
    reused: dict[str, Any] = {}
    if stop_at is not None and reuse_run is not None:
        reused = taken(db, workflow, definition, start["id"], stop_at, reuse_run, stop_before, number=number,
                       actor_id=actor.id)
    if pinned:  # the editor's pins (plan 30): their data, and no run of what leads only to them
        # a run to a package's step: its calls run, pinned or not (code review of 1.2.1: a pinned call never called it)
        cut = packages.through(definition, start["id"], stop_at, stop_before)[2]
        calls = cut.calls if cut is not None else frozenset()
        pins = {node_id: pin for node_id, pin in _pins(definition, pinned).items() if node_id not in calls}
        reused = {**reused, **pins, **{node_id: {"outputs": {}, "input": [], "status": "skipped", "times": 0}
                                       for node_id in leading_only_to(definition, set(pins),
                                                                      ({stop_at} | calls) - {None})
                                       if node_id not in reused}}
    mail = None
    if start["id"] in reused:
        items = reused[start["id"]]["outputs"].get("main", [])
    elif start["type"] == "webhookTrigger":
        raise Invalid([FieldProblem("webhook_call", WAITS_FOR_A_CALL)])  # the editor listens on this field
    elif start["type"] in chats.KINDS:  # the newest message its place got (plan 36), else it says there is none
        try:
            items = [{"json": chats.newest(db, box, actor, workflow.id, start)}]
        except StepFailed as failed:
            raise Invalid([FieldProblem(None, failed.message)]) from None
    else:
        items = nodes.REGISTRY[start["type"]].sample_items(start)
        if start["type"] == mailboxes.STEP and (raw := mailboxes.newest(db, box, actor, workflow.id, start)):
            mail = mailitem.read(raw)  # the newest mail of its folder, when there is one
            items = [{"json": {**mail[0], "attachments": []}}]
    try:
        execution = queue_run(db, workflow, environment="uat", start_node=start, definition=definition,
                              version_number=number, items=items, triggered_by=actor.id, stop_at=stop_at,
                              reused=reused, debug=stop_at is not None or bool(pinned),  # a debug run (plans 26, 30)
                              stop_before=stop_before)
    except QueueFull:
        raise Invalid([FieldProblem(None, QUEUE_FULL)]) from None
    except WorkflowGone:  # it went to the trash since it was read
        raise NotFound() from None
    if mail is not None:
        params = nodes.REGISTRY[start["type"]].merged_params(start.get("params"))
        mailboxes.attach(db, files, execution, mail[0], mail[1], params.get("attachments") is not False)
    audit.record(db, "workflow.run_started", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"run": execution.id, "version": number, "trigger": start["type"],
                          **({"debug": True} if execution.debug else {})}, ip=ip)
    return execution


def _start_production(db: Session, actor: User, workflow: Any, start_node_id: str | None, ip: str | None) -> Execution:
    """A run by hand of the production version, in production (plan 28): refused without a production version, while
    production is off, and for a Webhook start (its address starts it). The switch is read again under the workflow's
    lock (while_on)."""
    version = workflow.production_version
    if version is None:
        raise Invalid([FieldProblem(None, workflows.PRODUCTION_FIRST)])
    if not workflow.production_active:
        raise Invalid([FieldProblem(None, PRODUCTION_OFF)])
    start = _start_node(version.definition, start_node_id)
    if start["type"] == "webhookTrigger":
        raise Invalid([FieldProblem(None, PRODUCTION_BY_ADDRESS)])
    if start["type"] not in HAND_STARTS:
        raise Invalid([FieldProblem(None, PRODUCTION_BY_ITS_START)])
    try:
        execution = queue_run(db, workflow, environment="production", start_node=start, definition=version.definition,
                              version_number=version.number, items=nodes.REGISTRY[start["type"]].sample_items(start),
                              triggered_by=actor.id, while_on=True)
    except QueueFull:
        raise Invalid([FieldProblem(None, QUEUE_FULL)]) from None
    except WorkflowGone:  # since it was read: the trash, production switched off, or another version saved
        db.refresh(workflow)
        if workflow.deleted_at is not None:
            raise NotFound() from None
        raise Invalid([FieldProblem(None, PRODUCTION_OFF if not workflow.production_active
                                    else PRODUCTION_CHANGED)]) from None
    audit.record(db, "workflow.run_started", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"run": execution.id, "version": version.number, "trigger": start["type"],
                          "environment": "production"}, ip=ip)
    return execution


def list_runs(db: Session, viewer: Viewer, workflow_id: int, *, status: str | None = None,
              environment: str | None = None, trigger: str | None = None, page: int = 1) -> Page:
    """The workflow's runs, the newest first, one page of PAGE_SIZE."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    conditions = [Execution.workflow_id == workflow_id, Execution.debug.is_(False)]  # a debug run is no run here
    if status:
        conditions.append(Execution.status == status)
    if environment:
        conditions.append(Execution.environment == environment)
    if trigger:  # of no such type: none (PostgreSQL refuses a NUL in a text)
        conditions.append(Execution.trigger_type == trigger if trigger in nodes.REGISTRY else false())
    total = db.scalar(select(func.count()).select_from(Execution).where(*conditions)) or 0
    pages = max(1, math.ceil(total / PAGE_SIZE))
    shown = min(max(page, 1), pages)
    found = db.scalars(select(Execution).options(defer(Execution.definition), defer(Execution.start_items))
                       .where(*conditions).order_by(Execution.queued_at.desc(), Execution.id.desc())
                       .limit(PAGE_SIZE).offset((shown - 1) * PAGE_SIZE)).all()
    return Page(workflow=workflow, items=list(found), total=total, page=shown, pages=pages)


def editor_run(db: Session, user: User, workflow_id: int) -> Execution | None:
    """The person's newest run of the editor's content of the workflow, debug or not (plan 26): what the editor
    shows when it opens. NotFound for a workflow they do not see."""
    workflow = workflows.get_visible(db, user, workflow_id)
    # what their canvas shows: the editor's content, or the UAT version for one who may not edit (plan 21;
    # review of plan 26, I3); a run of a saved version by an editor (the workflow's page) is none
    if roles.at_least(roles.workflow_role(db, user, workflow), "editor"):
        version = Execution.version_number.is_(None)
    elif workflow.uat_version is not None:
        version = Execution.version_number == workflow.uat_version.number
    else:
        return None
    return db.scalars(select(Execution).where(Execution.workflow_id == workflow.id, Execution.triggered_by == user.id,
                                              Execution.environment == "uat", version)
                      .order_by(Execution.id.desc()).limit(1)).first()


def get_run(db: Session, viewer: Viewer, run_id: int) -> tuple[Execution, Workflow]:
    execution = by_id(db, Execution, run_id)
    if execution is None:
        raise NotFound()
    return execution, workflows.get_visible(db, viewer, execution.workflow_id)


def steps(db: Session, run_id: int) -> list[ExecutionStep]:
    """The run's steps, their data read only when somebody asks a step for them (audit of 24. 12.: the editor asks for a
    run every second while it goes on, and got 60 MB out of the database for an answer of 16 KB)."""
    return list(db.scalars(select(ExecutionStep).options(
        defer(ExecutionStep.input), defer(ExecutionStep.outputs), defer(ExecutionStep.log), defer(ExecutionStep.made_of))
        .where(ExecutionStep.execution_id == run_id).order_by(ExecutionStep.position)))


def step_data(db: Session, viewer: Viewer, run_id: int, node_id: str) -> ExecutionStep:
    get_run(db, viewer, run_id)
    if has_control_characters(node_id) or len(node_id) > 64:  # no such step (PostgreSQL refuses a NUL)
        raise NotFound()
    found = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id,  # its last record (review
                                                  ExecutionStep.node_id == node_id)  # of plans 74-75, M7: a loop's)
                      .order_by(ExecutionStep.position.desc()).limit(1))
    if found is None:
        raise NotFound()
    return found


def file(db: Session, viewer: Viewer, run_id: int, file_id: str) -> RunFile:
    get_run(db, viewer, run_id)
    found = db.get(RunFile, file_id) if file_id.isascii() and len(file_id) <= 32 else None
    if found is None or found.execution_id != run_id or found.deleted_at is not None:
        raise NotFound()
    return found


def downloaded(db: Session, viewer: Viewer, found: RunFile, *, ip: str | None = None) -> None:
    """A person takes a file out of a run: the audit log says who and from which one, an admin of the instance too, who
    opens any run (the owner, 28. 12.: somebody has to look after the flow of a person who left). A service key is nobody:
    the API log has what it asked for."""
    if isinstance(viewer, User):
        workflow_id = db.scalar(select(Execution.workflow_id).where(Execution.id == found.execution_id))
        audit.record(db, "workflow.run_file_downloaded", actor=viewer, target_type="workflow", target_id=workflow_id,
                     details={"run": found.execution_id, "file": found.id}, ip=ip)


def cancel(db: Session, actor: User, run_id: int, *, ip: str | None = None) -> Execution:
    execution, workflow = get_run(db, actor, run_id)
    roles.require_workflow(db, actor, workflow, "runner")
    return stop(db, actor, execution, ip=ip)


def stop(db: Session, actor: User, execution: Execution, *, ip: str | None = None) -> Execution:
    """Stop a run for one who may (cancel; an admin of the instance: runs/going.py)."""
    if execution.status in queue.FINISHED:  # nothing to stop, nothing to record (review M3)
        raise Invalid([FieldProblem(None, RUN_ENDED)])
    stopped = queue.cancel(db, execution.id, utcnow())
    audit.record(db, "workflow.run_canceled", actor=actor, target_type="workflow", target_id=execution.workflow_id,
                 details={"run": execution.id}, ip=ip)
    return stopped
