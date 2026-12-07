# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installing, listing, exporting and deleting custom steps (plan 59, Task 4): an instance's admin only (the web
section checks it). A version of a step is one content: installed again with other content it is refused; the same
file again changes nothing. A step is deleted only while no workflow uses it (its UAT, production or newest version
names it, the workflow in the trash too, or a run that has not finished carries it); the audit log records each change.
The editor's step types follow only what is committed: the web section refreshes the registry after its commit."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from .. import audit
from ..i18n_keys import N_
from ..models import CustomStep, Execution, User, Workflow, WorkflowVersion
from ..projects import FieldProblem, Invalid, NotFound
from . import format as step_format
from . import registry

OTHER_CONTENT = N_("{name} {version} is already installed with other content: give the file another version.")
IN_USE = N_("{name} is used by these workflows: {workflows}. Take it out of them first.")


@dataclass(frozen=True)
class Installed:
    row: CustomStep
    used_by: list[dict[str, Any]]  # used_by(): {"id", "name", "where"}


UNFINISHED = ("queued", "running", "waiting")  # a run that still carries its copy of the definition


def _holds(definition: Any, step_type: str) -> bool:
    return isinstance(definition, dict) and any(
        isinstance(node, dict) and node.get("type") == step_type for node in definition.get("nodes", []))


def used_by(db: Session, step_type: str) -> list[dict[str, Any]]:
    """The workflows that use `step_type` ({"id", "name", "where"}, by name), and where: its "uat", "production" or
    "newest" version, a "run" not finished carrying it, "trash" (in the trash: it may come back; review of plans
    55-59, M8). The section shows them by version (plan 60, the owner, 7. 12.)."""
    newest = select(WorkflowVersion.workflow_id, func.max(WorkflowVersion.id).label("id")) \
        .group_by(WorkflowVersion.workflow_id).subquery()
    like = f'%"{step_type}"%'
    found: dict[int, dict[str, Any]] = {}

    def mark(workflow: Workflow, where: str) -> None:
        entry = found.setdefault(workflow.id, {"id": workflow.id, "name": workflow.name, "where": []})
        if where not in entry["where"]:
            entry["where"].append(where)

    for workflow, newest_id in db.execute(select(Workflow, newest.c.id).join(newest, newest.c.workflow_id == Workflow.id)):
        places = {"uat": workflow.uat_version_id, "production": workflow.production_version_id, "newest": newest_id}
        holding = {version.id for version in db.scalars(select(WorkflowVersion).where(
            WorkflowVersion.id.in_([one for one in places.values() if one]),
            cast(WorkflowVersion.definition, String).like(like))) if _holds(version.definition, step_type)}
        for where, version_id in places.items():
            if version_id in holding:
                mark(workflow, where)
        if workflow.id in found and workflow.deleted_at is not None:
            mark(workflow, "trash")
    for workflow, carried in db.execute(select(Workflow, Execution.definition).join(
            Execution, Execution.workflow_id == Workflow.id).where(
            Execution.status.in_(UNFINISHED), cast(Execution.definition, String).like(like))):
        if _holds(carried, step_type):
            mark(workflow, "run")
    return sorted(found.values(), key=lambda one: (one["name"].lower(), one["id"]))


def installed(db: Session) -> list[Installed]:
    return [Installed(row, used_by(db, registry.type_of(row.step_id, row.version)))
            for row in db.scalars(select(CustomStep).order_by(CustomStep.step_id, CustomStep.id))]


PROTOCOL_NAMES = {"smb": "SMB", "ftp": "FTP", "ssh": "SSH", "sql": "SQL", "smtp": "SMTP"}


def hosts_of(step: dict[str, Any]) -> list[str]:
    """Every host the step may reach: those of HTTP as they are, the others with their protocol (review of plan 61, I3:
    a step that reached only SSH said Nothing on the network before it was installed)."""
    allowed = step.get("allowed") or {}
    return [*allowed.get("http", []), *(f"{PROTOCOL_NAMES.get(protocol, protocol)}: {host}"
                                        for protocol in step_format.PROTOCOLS if protocol != "http"
                                        for host in allowed.get(protocol, []))]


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


def _row(db: Session, step_id: str, version: str) -> CustomStep | None:
    return db.scalar(select(CustomStep).where(CustomStep.step_id == step_id, CustomStep.version == version))


def refuse_other_content(db: Session, data: dict[str, Any]) -> None:
    there = _row(db, data["id"], data["version"])
    if there is not None and json.dumps(there.data, sort_keys=True) != json.dumps(data, sort_keys=True):
        raise Invalid([FieldProblem("file", OTHER_CONTENT, {"name": data["name"], "version": data["version"]})])


def install(db: Session, actor: User, data: Any, ip: str | None) -> CustomStep:
    step = step_format.check(data)
    refuse_other_content(db, step)
    row = _row(db, step["id"], step["version"])
    if row is None:
        row = CustomStep(step_id=step["id"], version=step["version"], data=step, installed_by=actor.id)
        db.add(row)
        db.flush()
        audit.record(db, "custom_step.installed", actor=actor, target_type="custom_step", target_id=row.id,
                     details={"id": step["id"], "version": step["version"], "hosts": hosts_of(step),
                              "recipients": recipients_of(step)}, ip=ip)  # every host (security review, L5)
    return row


def get(db: Session, row_id: int) -> CustomStep:
    row = db.get(CustomStep, row_id)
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
    users = [one["name"] for one in used_by(db, registry.type_of(row.step_id, row.version))]
    if users:
        raise Invalid([FieldProblem(None, IN_USE, {"name": f"{row.data.get('name')} {row.version}",
                                                   "workflows": ", ".join(users[:10])})])
    audit.record(db, "custom_step.deleted", actor=actor, target_type="custom_step", target_id=row.id,
                 details={"id": row.step_id, "version": row.version}, ip=ip)
    db.delete(row)
    db.flush()


def version_key(version: str) -> tuple[int, ...]:
    """A version's numbers, to compare (1.10.0 after 1.9.0)."""
    return tuple(int(part) for part in version.split("."))


def delete_unused(db: Session, actor: User, step_id: str, ip: str | None) -> list[str]:
    """Every version of `step_id` no workflow uses, except the newest (plan 60, the owner, 7. 12.); the versions
    deleted, each audited as Delete is."""
    rows = sorted(db.scalars(select(CustomStep).where(CustomStep.step_id == step_id)),
                  key=lambda row: version_key(row.version))
    gone = []
    for row in rows[:-1]:
        if not used_by(db, registry.type_of(row.step_id, row.version)):
            delete(db, actor, row.id, ip)
            gone.append(row.version)
    return gone
