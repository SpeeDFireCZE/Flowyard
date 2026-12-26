# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installing, listing, exporting and deleting custom steps (plan 59, Task 4): an instance's admin only (the web
section checks it). A version of a step is one content: installed again with other content it is refused; the same
file again changes nothing. A step is deleted only while no workflow uses it (its UAT, production or newest version
names it, the workflow in the trash too, or a run that has not finished carries it); the audit log records each change.
The editor's step types follow only what is committed: the web section refreshes the registry after its commit."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from .. import audit, strict_json
from ..db import added, removed
from ..engine import listed
from ..i18n_keys import N_
from ..models import CustomStep, Execution, User, Workflow, WorkflowVersion
from ..projects import FieldProblem, Invalid, NotFound, by_id
from . import format as step_format
from . import registry

OTHER_CONTENT = N_("{name} {version} is already installed with other content: give the file another version.")
IN_USE = N_("{name} is used by these workflows: {workflows}. Take it out of them first.")


@dataclass(frozen=True)
class Installed:
    row: CustomStep
    used_by: list[dict[str, Any]]  # users(): {"id", "name", "where"}


UNFINISHED = ("queued", "running", "waiting")  # a run that still carries its copy of the definition
PLACES = ("uat", "production", "newest", "trash", "run")


def _types_of(definition: dict[str, Any]) -> set[str]:
    """The custom steps a definition names."""
    kinds = {node.get("type") for node in listed(definition, "nodes")}
    return {one for one in kinds if isinstance(one, str) and one.startswith(registry.PREFIX)}


def users(db: Session) -> dict[str, list[dict[str, Any]]]:
    """{step type: the workflows that use it ({"id", "name", "where"}, by name)}, and where: its "uat", "production" or
    "newest" version, a "run" not finished carrying it, "trash" (in the trash: it may come back; review of plans
    55-59, M8). The section shows them by version (plan 60, the owner, 7. 12.). Two questions in all: one for each
    version and workflow was 479 of them for 10 and 44 (audit of 24. 12. 2026)."""
    newest = select(func.max(WorkflowVersion.id).label("id")).group_by(WorkflowVersion.workflow_id).subquery()
    found: dict[str, dict[int, tuple[str, set[str]]]] = {}

    def mark(definition: Any, workflow: Any, where: set[str]) -> None:
        for step_type in _types_of(definition):
            found.setdefault(step_type, {}).setdefault(workflow.id, (workflow.name, set()))[1].update(where)

    def named(definition: Any) -> Any:
        return cast(definition, String).like(f'%"{registry.PREFIX}%')

    columns = Workflow.id, Workflow.name, Workflow.uat_version_id, Workflow.production_version_id, Workflow.deleted_at
    for row in db.execute(select(*columns, WorkflowVersion.id.label("version_id"), newest.c.id.label("newest_id"),
                                 WorkflowVersion.definition).join(WorkflowVersion, WorkflowVersion.workflow_id == Workflow.id)
                          .outerjoin(newest, newest.c.id == WorkflowVersion.id).where(
            or_(WorkflowVersion.id.in_((Workflow.uat_version_id, Workflow.production_version_id)), newest.c.id.is_not(None)),
            named(WorkflowVersion.definition))):
        at = {"uat": row.uat_version_id, "production": row.production_version_id, "newest": row.newest_id}
        mark(row.definition, row, {place for place, version_id in at.items() if version_id == row.version_id}
             | ({"trash"} if row.deleted_at is not None else set()))
    for row in db.execute(select(Workflow.id, Workflow.name, Execution.definition).join(
            Execution, Execution.workflow_id == Workflow.id).where(Execution.status.in_(UNFINISHED), named(Execution.definition))):
        mark(row.definition, row, {"run"})
    return {step_type: sorted(({"id": number, "name": name, "where": [one for one in PLACES if one in where]}
                               for number, (name, where) in workflows.items()), key=lambda one: (one["name"].lower(), one["id"]))
            for step_type, workflows in found.items()}


def _uses(among: dict[str, list[dict[str, Any]]], row: CustomStep) -> list[dict[str, Any]]:
    return among.get(registry.type_of(row.step_id, row.version), [])


def installed(db: Session) -> list[Installed]:
    among = users(db)
    return [Installed(row, _uses(among, row))
            for row in db.scalars(select(CustomStep).order_by(CustomStep.step_id, CustomStep.id))]


def hosts_of(step: dict[str, Any]) -> list[str]:
    """Every host the step may reach: those of HTTP as they are, the others with their protocol (review of plan 61, I3:
    a step that reached only SSH said Nothing on the network before it was installed)."""
    allowed = step.get("allowed") or {}
    return [*allowed.get("http", []), *(f"{protocol.upper()}: {host}" for protocol in step_format.PROTOCOLS
                                        if protocol != "http" for host in allowed.get(protocol, []))]


def recipients_of(step: dict[str, Any]) -> list[str]:
    """Where the step's email goes, as written (an address or an expression), each once: an email block reaches
    any address, not only its hosts (security review of 7. 12., L2)."""
    found: list[str] = []
    for operation in step.get("operations", []):
        for block in operation.get("blocks", []):
            if block.get("use") == "email":
                for key in ("to", "cc", "bcc"):
                    if block.get(key) and block[key] not in found:
                        found.append(block[key])
    return found


def summary(data: Any) -> dict[str, Any]:
    """A file checked (Invalid otherwise) and what an admin should see before it is installed."""
    step = step_format.check(data)
    return {"data": step, "hosts": hosts_of(step), "recipients": recipients_of(step),
            "operations": [one["label"] for one in step["operations"]],
            "credential": (step.get("credential") or {}).get("kind")}


def same_there(db: Session, data: dict[str, Any]) -> CustomStep | None:
    """The version of the step as it is installed; Invalid when it is with other content."""
    there = db.scalar(select(CustomStep).where(CustomStep.step_id == data["id"], CustomStep.version == data["version"]))
    if there is not None and not strict_json.same_after_a_browser(there.data, data):
        raise Invalid([FieldProblem("file", OTHER_CONTENT, {"name": data["name"], "version": data["version"]})])
    return there


def install(db: Session, actor: User, data: Any, ip: str | None) -> CustomStep:
    step = step_format.check(data)
    if (there := same_there(db, step)) is not None:
        return there
    row = CustomStep(step_id=step["id"], version=step["version"], data=step)
    if not added(db, row):  # another admin installed it meanwhile
        return same_there(db, step) or row
    audit.record(db, "custom_step.installed", actor=actor, target_type="custom_step", target_id=row.id,
                 details={"id": step["id"], "version": step["version"], "hosts": hosts_of(step),
                          "recipients": recipients_of(step)}, ip=ip)  # every host (security review, L5)
    return row


def get(db: Session, row_id: int) -> CustomStep:
    row = by_id(db, CustomStep, row_id)
    if row is None:
        raise NotFound()
    return row


def exported(db: Session, actor: User, row_id: int, ip: str | None) -> CustomStep:
    row = get(db, row_id)
    audit.record(db, "custom_step.exported", actor=actor, target_type="custom_step", target_id=row.id,
                 details={"id": row.step_id, "version": row.version}, ip=ip)
    return row


def delete(db: Session, actor: User, row_id: int, ip: str | None) -> None:
    row = get(db, row_id)
    if using := [one["name"] for one in _uses(users(db), row)]:
        raise Invalid([FieldProblem(None, IN_USE, {"name": f"{row.data.get('name')} {row.version}",
                                                   "workflows": ", ".join(using[:10])})])
    if not _delete(db, actor, row, ip):
        raise NotFound()


def _delete(db: Session, actor: User, row: CustomStep, ip: str | None) -> bool:
    if not removed(db, row):
        return False
    audit.record(db, "custom_step.deleted", actor=actor, target_type="custom_step", target_id=row.id,
                 details={"id": row.step_id, "version": row.version}, ip=ip)
    return True


def version_key(version: str) -> tuple[int, ...]:
    """A version's numbers, to compare (1.10.0 after 1.9.0)."""
    return tuple(int(part) for part in version.split("."))


def delete_unused(db: Session, actor: User, step_id: str, ip: str | None) -> list[str]:
    """Every version of `step_id` no workflow uses, except the newest (plan 60, the owner, 7. 12.); the versions
    deleted, each audited as Delete is."""
    rows = sorted(db.scalars(select(CustomStep).where(CustomStep.step_id == step_id)),
                  key=lambda row: version_key(row.version))
    among = users(db)
    return [row.version for row in rows[:-1] if not _uses(among, row) and _delete(db, actor, row, ip)]
