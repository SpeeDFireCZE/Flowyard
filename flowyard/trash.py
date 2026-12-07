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
  workflows of it in the trash. purge_expired() does that for what stayed longer than the days, at
  most once an hour (TrashCleaner, a thread of the process: Flowyard has no task scheduler yet);
  the same round takes the files of runs that went with a purged workflow off the disk.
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
from .db import savepoint
from .i18n_keys import N_
from .models import ADMIN_ROLES, Project, User, Workflow, utcnow
from .projects import FieldProblem, Invalid, NotFound, known_id
from .roles import Forbidden
from .text_keys import fold

log = logging.getLogger("flowyard.trash")

RETENTION_KEY = "trash.retention_days"
DEFAULT_RETENTION_DAYS = 30
RETENTION_RANGE = (1, 3650)
KINDS = ("workflow", "project")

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


def _allowed(actor: Any) -> None:
    if not isinstance(actor, User) or actor.disabled or actor.instance_role not in ADMIN_ROLES:
        raise Forbidden(TRASH_FORBIDDEN)


def retention_days(db: Session) -> int:
    stored = instance_settings.get(db, RETENTION_KEY)
    return int(stored) if stored and stored.isascii() and stored.isdigit() else DEFAULT_RETENTION_DAYS


def set_retention_days(db: Session, actor: User, days: int, *, ip: str | None) -> bool:
    """How many days what is deleted stays in the trash (ValueError outside RETENTION_RANGE);
    whether it changed (audit settings.changed)."""
    _allowed(actor)
    low, high = RETENTION_RANGE
    if isinstance(days, bool) or not isinstance(days, int) or not low <= days <= high:
        raise ValueError(f"{RETENTION_KEY} must be a whole number from {low} to {high}")
    previous = retention_days(db)
    if previous == days:
        return False
    instance_settings.set(db, RETENTION_KEY, str(days))
    audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id=RETENTION_KEY,
                 details={"changes": {RETENTION_KEY: {"from": previous, "to": days}}}, ip=ip)
    return True


def list_trash(db: Session, actor: User) -> list[TrashItem]:
    """What is in the trash, what goes for good first at the top."""
    _allowed(actor)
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
    items += [TrashItem("project", project.id, project.name, None, project.deleted_at, name, project.deleted_at + keep,
                        inside.get(project.id, 0))
              for project, name in db.execute(select(Project, who.name).outerjoin(who, who.id == Project.deleted_by)
                                              .where(Project.deleted_at.is_not(None)))]
    return sorted(items, key=lambda item: (item.deleted_at, item.kind, item.id))


def _trashed(db: Session, kind: str, item_id: Any) -> Workflow | Project:
    if kind == "workflow":
        model = Workflow
    elif kind == "project":
        model = Project
    else:
        model = None
    found = db.get(model, item_id) if model is not None and isinstance(item_id, int) and known_id(item_id) else None
    if found is None or found.deleted_at is None:
        raise NotFound()
    return found


def _name_taken(db: Session, project: Project) -> bool:
    return db.scalar(select(Project.id).where(Project.kind == "team", Project.deleted_at.is_(None),
                                              Project.name_key == fold(project.name)).limit(1)) is not None


def restore(db: Session, actor: User, kind: str, item_id: int, *, ip: str | None = None) -> None:
    """Bring a workflow or project back from the trash (T5); Invalid when it cannot come back yet.
    A workflow's project is locked live (projects.lock_live), so it cannot go to the trash at the
    same moment; a name taken meanwhile meets the unique index and ends as NAME_TAKEN; a row gone
    meanwhile (purged) as NotFound."""
    _allowed(actor)
    item = _trashed(db, kind, item_id)
    if isinstance(item, Workflow):
        try:
            projects.lock_live(db, item.project_id)
        except NotFound:
            raise Invalid([FieldProblem(None, PROJECT_FIRST)]) from None
    elif _name_taken(db, item):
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


def _purge_workflow(db: Session, actor: User | None, workflow: Workflow, ip: str | None, box: Any = None) -> None:
    tag_ids = [tag.id for tag in workflow.tags]
    workflow_id, name, project_id = workflow.id, workflow.name, workflow.project_id
    from .runs import failure_actions  # it reads the workflows, which read the trash

    failure_actions.forget(db, workflow_id=workflow_id)  # no action runs a new workflow with its id (SQLite)
    from .credentials import cleanup as credentials  # the trash is read by the credentials' rights

    if db.scalar(select(Workflow.deleted_at).where(Workflow.id == workflow_id)) is not None:  # still in the trash
        credentials.forget_of_workflow(db, actor, workflow_id, ip, box=box)  # its credentials go with it (plan 24)
    gone = db.execute(delete_rows(Workflow).where(Workflow.id == workflow_id, Workflow.deleted_at.is_not(None))
                      .execution_options(synchronize_session=False)).rowcount  # versions and tag links by ON DELETE
    if not gone:  # another admin or process purged it meanwhile, or it was restored: nothing to record
        return
    workflow_tags.drop_orphans(db, tag_ids)
    audit.record(db, "workflow.purged", actor=actor, actor_email=None if actor else "trash", target_type="workflow",
                 target_id=workflow_id, details={"name": name, "project_id": project_id}, ip=ip)


def _purge_project(db: Session, actor: User | None, project: Project, ip: str | None, box: Any = None) -> None:
    """The project and its workflows in the trash, for good; Invalid while a live workflow is in it
    (it would go with it: the foreign key, RESTRICT, refuses that anyway)."""
    if db.scalar(select(Workflow.id).where(Workflow.project_id == project.id, Workflow.deleted_at.is_(None)).limit(1)):
        raise Invalid([FieldProblem(None, LIVE_INSIDE)])
    for workflow in db.scalars(select(Workflow).where(Workflow.project_id == project.id,
                                                      Workflow.deleted_at.is_not(None))):
        _purge_workflow(db, actor, workflow, ip, box)
    project_id, name = project.id, project.name
    if db.scalar(select(Project.deleted_at).where(Project.id == project_id)) is not None:  # still in the trash
        from .credentials import cleanup as credentials  # the trash is read by the credentials' rights

        credentials.forget_of_project(db, actor, project_id, ip, box=box)  # their secrets in a vault too (plan 24, I4)
    try:
        with savepoint(db):
            gone = db.execute(delete_rows(Project).where(Project.id == project_id, Project.deleted_at.is_not(None))
                              .execution_options(synchronize_session=False)).rowcount  # members, key choices by ON DELETE
    except IntegrityError:  # a workflow put in meanwhile
        raise Invalid([FieldProblem(None, LIVE_INSIDE)]) from None
    if not gone:
        return
    audit.record(db, "project.purged", actor=actor, actor_email=None if actor else "trash", target_type="project",
                 target_id=project_id, details={"name": name}, ip=ip)


def purge(db: Session, actor: User, kind: str, item_id: int, *, ip: str | None = None, box: Any = None) -> None:
    """Delete a workflow or project in the trash for good (T6)."""
    _allowed(actor)
    item = _trashed(db, kind, item_id)
    if isinstance(item, Workflow):
        _purge_workflow(db, actor, item, ip, box)
    else:
        _purge_project(db, actor, item, ip, box)


def purge_expired(db: Session, now: datetime, box: Any = None) -> int:
    """Delete for good what stayed in the trash longer than the days (T6); how many it deleted."""
    before = now - timedelta(days=retention_days(db))
    gone = 0
    for workflow in db.scalars(select(Workflow).where(Workflow.deleted_at.is_not(None), Workflow.deleted_at < before)):
        _purge_workflow(db, None, workflow, None, box)
        gone += 1
    for project in db.scalars(select(Project).where(Project.deleted_at.is_not(None), Project.deleted_at < before)):
        try:
            _purge_project(db, None, project, None, box)
        except Invalid:  # a live workflow keeps it; said in the log, left in the trash
            log.warning("the trash keeps project %s: a live workflow is in it", project.id)
            continue
        gone += 1
    return gone


class TrashCleaner:
    """Empties the trash of what stayed too long, one round at a time: Settings → Tasks runs it (plan 31; a thread
    of its own before)."""

    def __init__(self, database: Any, files: Any = None, box: Any = None) -> None:
        self.database, self.box = database, box  # the box: credentials' own secrets in a vault go too (plan 24)
        self.files = files  # flowyard.files: the folders of runs that went with a workflow are swept

    def _round(self) -> tuple[int, list[str]]:
        """One round (Settings → Tasks: Empty the trash, plan 31): how many went for good, and the parts that
        failed."""
        gone, failed = 0, []
        try:
            with self.database.session() as db:
                gone = purge_expired(db, utcnow(), self.box)
                db.commit()
            if gone:
                log.info("the trash: %s deleted for good after their days", gone)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("emptying the trash failed", exc_info=True)
            failed.append("trash")
        if self.files is None:
            return gone, failed
        try:  # after the commit: a rolled-back purge keeps its files
            with self.database.session() as db:
                swept = self.files.sweep(db)
            if swept:
                log.info("the files of %s runs that are gone were taken off the disk", swept)
        except Exception:  # noqa: BLE001 - the next round tries again
            log.warning("sweeping the files of runs failed", exc_info=True)
            failed.append("files")
        return gone, failed
