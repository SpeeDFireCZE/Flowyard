# SPDX-License-Identifier: AGPL-3.0-or-later
"""The trash (design of the trash, T1-T7): what was deleted, until it is restored or gone for good.

A deleted workflow or team project only gets deleted_at (workflows.delete, projects.delete), and
then nobody sees it (projects.visible_condition, projects.workflow_condition). Here the admins of
the instance:
- list what is in the trash, with when each goes for good (trash.retention_days, 30 by default,
  1 to 3650);
- restore: a workflow only into a live project (PROJECT_FIRST), switched off and out of production,
  so it is deployed again; a project only while no live team project took its name (NAME_TAKEN);
- delete for good: a workflow with its versions and the tags nobody else has, a project after the
  workflows of it in the trash; then their credentials' own secrets in a vault. empty() does that for what stayed
  longer than the days, each thing in a transaction of its own (Settings → Tasks: Empty the trash), and takes the files
  of runs that went with a purged workflow off the disk.
"""
from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete as delete_rows
from sqlalchemy import func, select
from sqlalchemy import update as update_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, joinedload

from . import audit, instance_settings, projects, workflow_tags
from .credentials import cleanup, keeping
from .db import begin_writing, savepoint
from .i18n_keys import N_
from .models import Project, User, Workflow, utcnow
from .projects import FieldProblem, Invalid, NotFound, by_id
from .roles import require_admin
from .runs import failure_actions
from .text_keys import fold
from .whole_numbers import whole

log = logging.getLogger("flowyard.trash")

RETENTION_KEY = "trash.retention_days"
DEFAULT_RETENTION_DAYS = 30
RETENTION_RANGE = (1, 3650)
KINDS = {"workflow": Workflow, "project": Project}

TRASH_FORBIDDEN = N_("Only the admins of the instance see the trash.")
PROJECT_FIRST = N_("Its project is in the trash too. Restore the project first.")
NAME_TAKEN = N_("A team project of this name exists. Rename one of them first.")
LIVE_INSIDE = N_("A live workflow is in this project. Move it out first.")


@dataclasses.dataclass(frozen=True)
class TrashItem:
    kind: str  # "workflow" or "project"
    id: int
    name: str
    project_name: str | None  # a workflow's project as the reader calls it ("Personal: Mia"); None for a project
    deleted_at: datetime
    deleted_by_name: str | None  # None once that account is gone
    purge_at: datetime
    workflows_inside: int = 0  # a project: its workflows in the trash, which go for good with it


def retention_days(db: Session) -> int:
    return whole(instance_settings.get(db, RETENTION_KEY), *RETENTION_RANGE) or DEFAULT_RETENTION_DAYS


def set_retention_days(db: Session, actor: User, days: int, *, ip: str | None) -> bool:
    """How many days what is deleted stays in the trash (ValueError outside RETENTION_RANGE);
    whether it changed (audit settings.changed)."""
    require_admin(actor, TRASH_FORBIDDEN)
    instance_settings.check_whole(RETENTION_KEY, days, RETENTION_RANGE)
    previous = retention_days(db)
    if previous == days:
        return False
    instance_settings.set(db, RETENTION_KEY, str(days))
    audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=RETENTION_KEY,
                 details={"changes": {RETENTION_KEY: {"from": previous, "to": days}}}, ip=ip)
    return True


def list_trash(db: Session, actor: User) -> list[TrashItem]:
    """What is in the trash, what goes for good first at the top."""
    require_admin(actor, TRASH_FORBIDDEN)
    keep = timedelta(days=retention_days(db))
    who, home = aliased(User), aliased(Project)
    items = [TrashItem("workflow", workflow.id, workflow.name, projects.label(project, actor), workflow.deleted_at, name,
                       workflow.deleted_at + keep)
             for workflow, project, name in db.execute(
                 select(Workflow, home, who.name).join(home, home.id == Workflow.project_id)
                 .options(joinedload(home.owner)).outerjoin(who, who.id == Workflow.deleted_by)
                 .where(Workflow.deleted_at.is_not(None)))]
    inside = dict(db.execute(select(Workflow.project_id, func.count()).where(Workflow.deleted_at.is_not(None))
                             .group_by(Workflow.project_id)).all())
    items += [TrashItem("project", project.id, projects.label(project, actor), None, project.deleted_at, name,
                        project.deleted_at + keep, inside.get(project.id, 0))
              for project, name in db.execute(select(Project, who.name).outerjoin(who, who.id == Project.deleted_by)
                                              .where(Project.deleted_at.is_not(None)))]
    return sorted(items, key=lambda item: (item.deleted_at, item.kind, item.id))


def _trashed(db: Session, kind: str, item_id: Any) -> Workflow | Project:
    model = KINDS.get(kind)
    found = by_id(db, model, item_id) if model is not None else None
    if found is None or found.deleted_at is None:
        raise NotFound()
    return found


def restore(db: Session, actor: User, kind: str, item_id: int, *, ip: str | None = None) -> None:
    """Bring a workflow or project back from the trash (T5); Invalid when it cannot come back yet.
    A workflow's project is locked live (projects.lock_live), so it cannot go to the trash at the
    same moment; a name taken meanwhile meets the unique index and ends as NAME_TAKEN; a row gone
    meanwhile (purged) as NotFound."""
    require_admin(actor, TRASH_FORBIDDEN)
    item = _trashed(db, kind, item_id)
    if isinstance(item, Workflow):
        try:
            projects.lock_live(db, item.project_id)
        except NotFound:
            raise Invalid([FieldProblem(None, PROJECT_FIRST)]) from None
    elif projects.team_name_taken(db, fold(item.name), except_id=None):
        raise Invalid([FieldProblem(None, NAME_TAKEN)])
    model = type(item)
    try:
        with savepoint(db):
            restored = db.execute(update_rows(model).where(model.id == item.id, model.deleted_at.is_not(None))
                                  .values(deleted_at=None, deleted_by=None)
                                  .execution_options(synchronize_session="fetch")).rowcount
    except IntegrityError:
        raise Invalid([FieldProblem(None, NAME_TAKEN)]) from None
    if not restored:
        raise NotFound()
    audit.record(db, f"{kind}.restored", actor=actor, target_type=kind, target_id=item.id,
                 details={"name": item.name}, ip=ip)


def _held(db: Session, model: Any, item_id: int) -> bool:
    """Whether it is in the trash still, held there until the transaction ends: a restore waits, and finds nothing."""
    begin_writing(db)
    return db.scalar(select(model.deleted_at).where(model.id == item_id).with_for_update()) is not None


def _purge_workflow(db: Session, actor: User | None, workflow: Workflow, ip: str | None) -> None:
    tag_ids = [tag.id for tag in workflow.tags]
    workflow_id, name, project_id = workflow.id, workflow.name, workflow.project_id
    failure_actions.forget(db, workflow_id=workflow_id)
    for credential in cleanup.of(db, workflow_id=workflow_id):  # they go with it (plan 24)
        cleanup.forget(db, actor, credential, ip)
    db.execute(delete_rows(Workflow).where(Workflow.id == workflow_id)
               .execution_options(synchronize_session=False))  # versions and tag links by ON DELETE
    workflow_tags.drop_orphans(db, tag_ids)
    audit.record(db, "workflow.purged", actor=actor, actor_email=None if actor else "trash", target_type="workflow",
                 target_id=workflow_id, details={"name": name, "project_id": project_id}, ip=ip)


def _purge_project(db: Session, actor: User | None, project: Project, ip: str | None) -> None:
    """The project and its workflows in the trash, for good; Invalid while a live workflow is in it
    (it would go with it: the foreign key, RESTRICT, refuses that anyway)."""
    for workflow in db.scalars(select(Workflow).where(Workflow.project_id == project.id,
                                                      Workflow.deleted_at.is_not(None))).all():
        if _held(db, Workflow, workflow.id):  # another may be deleting it
            _purge_workflow(db, actor, workflow, ip)
    project_id, name = project.id, project.name
    for credential in cleanup.of(db, project_id=project_id):  # the database's cascade said nothing (plan 24, I4)
        cleanup.forget(db, actor, credential, ip)
    try:
        with savepoint(db):
            db.execute(delete_rows(Project).where(Project.id == project_id)
                       .execution_options(synchronize_session=False))  # members, key choices by ON DELETE
    except IntegrityError:  # a workflow put in meanwhile
        raise Invalid([FieldProblem(None, LIVE_INSIDE)]) from None
    audit.record(db, "project.purged", actor=actor, actor_email=None if actor else "trash", target_type="project",
                 target_id=project_id, details={"name": name}, ip=ip)


def _purge(db: Session, actor: User | None, item: Workflow | Project, ip: str | None, box: Any) -> list[Any]:
    """The item for good; what its credentials keep in their vaults, to be cleaned once this is committed: cleaned
    before, a purge that failed left a project to restore whose credentials held nothing (audit of 24. 12. 2026).
    NotFound for one restored or purged meanwhile: what its credentials had in the vault went, and the workflow was back."""
    if not _held(db, type(item), item.id):
        raise NotFound()
    whose = {"workflow_id": item.id} if isinstance(item, Workflow) else {"project_id": item.id}
    kept = [keeping.left(db, box, credential) for credential in cleanup.of(db, **whose)]
    if isinstance(item, Workflow):
        _purge_workflow(db, actor, item, ip)
    else:
        _purge_project(db, actor, item, ip)
    return kept


def purge(db: Session, actor: User, kind: str, item_id: int, *, ip: str | None = None, box: Any = None) -> None:
    """Delete a workflow or project in the trash for good (T6). It commits, and then cleans the vaults."""
    require_admin(actor, TRASH_FORBIDDEN)
    kept = _purge(db, actor, _trashed(db, kind, item_id), ip, box)
    db.commit()
    keeping.clean(db, actor, kept, ip)


def _expired(db: Session) -> list[tuple[str, int]]:
    """What stayed in the trash longer than the days (T6), the workflows first."""
    before = utcnow() - timedelta(days=retention_days(db))
    return [(kind, item_id) for kind, model in KINDS.items()
            for item_id in db.scalars(select(model.id).where(model.deleted_at.is_not(None), model.deleted_at < before))]


def empty(database: Any, files: Any = None, box: Any = None) -> tuple[int, list[str]]:
    """One round of Settings → Tasks: Empty the trash (plan 31): how many went for good, and the parts that failed. Each
    in a transaction of its own: one that cannot go keeps no other (audit of 24. 12.: it undid all of them, every hour).
    `box`: the credentials' own secrets in a vault go too (plan 24); `files`: the folders of runs that went are swept."""
    gone, failed = 0, []
    try:
        with database.session() as db:
            expired = _expired(db)
    except Exception:  # noqa: BLE001 - the next round tries again
        log.warning("emptying the trash failed", exc_info=True)
        return 0, ["trash"]
    for kind, item_id in expired:
        try:
            with database.session() as db:
                kept = _purge(db, None, _trashed(db, kind, item_id), None, box)
            gone += 1
            with database.session() as db:
                keeping.clean(db, None, kept, None)
        except NotFound:  # restored, or gone with its project
            continue
        except Invalid:  # said in the log, left in the trash
            log.warning("the trash keeps project %s: a live workflow is in it", item_id)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("%s %s could not leave the trash", kind, item_id, exc_info=True)
            failed = ["trash"]
    if gone:
        log.info("the trash: %s deleted for good after their days", gone)
    if files is None:
        return gone, failed
    try:  # after the commit: a rolled-back purge keeps its files
        with database.session() as db:
            swept = files.sweep(db)
        if swept:
            log.info("the files of %s runs that are gone were taken off the disk", swept)
    except Exception:  # noqa: BLE001 - the next round tries again
        log.warning("sweeping the files of runs failed", exc_info=True)
        failed.append("files")
    return gone, failed
