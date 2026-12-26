# SPDX-License-Identifier: AGPL-3.0-or-later
"""Projects: who sees which, every user's personal project, and the changes to team projects.

The pages and the API only call this module, flowyard.workflows and flowyard.project_members, so
visibility is decided here and nowhere else (decisions R2-R6 of the workflows and projects design,
R4-R6 and R12 of the users and API keys design):
- an admin of the instance sees every project. Its default lists (the overview, the
  side panel, the project filter, the move dialog) hold only its personal project and the team
  projects; the personal projects of others come on request (include_others_personal) or by a
  direct link;
- anybody else sees their personal project and the team projects that they, or one of their
  groups, are a member of;
- a service key sees the team projects when one of its scopes reads them, never a personal one;
- what somebody may do in a project they see is their role there (flowyard.roles): an owner of
  the project changes and deletes it; any member of the instance creates a team project and owns
  it (the owner, 3. 12.);
- what somebody may not see does not exist for them: NotFound; what they see but their role does
  not allow is roles.Forbidden.

A change is checked first (Invalid lists every problem at its field), then written together with
its audit event in the caller's transaction. A save that changes nothing writes nothing. A row
that another request deletes between the check and the write is NotFound as well, never a
database error (not_found_if_gone). This module never imports the web layer; the pages turn a
FieldProblem into a forms.Problem."""
from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select, true
from sqlalchemy import update as update_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, joinedload
from sqlalchemy.orm.exc import StaleDataError

from . import audit, i18n, project_colors, roles
from .db import added, begin_writing, savepoint
from .i18n_keys import N_
from .models import ADMIN_ROLES, PERSONAL_COLOR, Project, ProjectMember, User, Workflow, WorkflowMember, utcnow
from .models.projects import MAX_PROJECT_DESCRIPTION, MAX_PROJECT_NAME, MAX_PROJECT_NAME_KEY
from .principals import ServiceKeyViewer, Viewer, key_limit_of, user_id_of
from .text_keys import LINE_BREAKS, fold, has_control_characters, one_line_break

# Ids are 32-bit on PostgreSQL; a larger number (from a crafted address) names nothing, and
# SQLite would refuse to even compare it.
MAX_ID = 2**31 - 1

PERSONAL = N_("Personal")
PERSONAL_OF = N_("Personal: {name}")
PERSONAL_OF_DELETED_USER = N_("Personal (deleted user)")

NAME_MISSING = N_("Enter a name.#of a project or workflow")
NAME_TOO_LONG = N_("The name can have at most {max} characters.#of a project or workflow")
NAME_NOT_ALLOWED = N_("The name contains characters that are not allowed.#of a project or workflow")
# What name_problems says by default; a group says it with keys of its own (flowyard.groups).
NAME_TEXTS = (NAME_MISSING, NAME_TOO_LONG, NAME_NOT_ALLOWED)
# fold() made the name longer than its key column (ligatures and the like come apart).
NAME_KEY_TOO_LONG = N_("The name is too long.")
NAME_TAKEN = N_("A project with this name exists already.")
COLOR_INVALID = N_("Choose a color.")
DESCRIPTION_TOO_LONG = N_("The description can have at most {max} characters.")
DESCRIPTION_NOT_ALLOWED = N_("The description contains characters that are not allowed.")
PERSONAL_NOT_CHANGED = N_("A personal project cannot be changed.")
PERSONAL_NOT_DELETED = N_("A personal project cannot be deleted.")
HAS_WORKFLOWS = N_("Move or delete its workflows first.")


@dataclasses.dataclass(frozen=True)
class FieldProblem:
    """What is wrong with one field of a change (field None: with the change as a whole): a
    translation key and the values of its placeholders ({max})."""

    field: str | None
    message: str
    values: Mapping[str, Any] = dataclasses.field(default_factory=dict)


class NotFound(LookupError):
    """The object does not exist, or not for this user (the same answer, so nobody can find out
    what exists)."""


class Invalid(ValueError):
    """The change was refused; `problems` says why, field by field."""

    def __init__(self, problems: Iterable[FieldProblem]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(problem.message for problem in self.problems))


def is_admin(viewer: Viewer) -> bool:
    """An admin of the instance (a service key is none)."""
    return isinstance(viewer, User) and viewer.instance_role in ADMIN_ROLES


def known_id(value: Any) -> bool:
    """False for anything no row can have as its id: no whole number, or one the column does not hold."""
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_ID


def by_id(db: Session, model: Any, row_id: Any) -> Any:
    """The row of a table by an id from outside; None where there is none."""
    return db.get(model, row_id) if known_id(row_id) else None


# --- checks shared with flowyard.workflows ------------------------------------------------------

def name_problems(name: str, *, max_length: int, max_key_length: int,
                  texts: tuple[str, str, str] = NAME_TEXTS) -> list[FieldProblem]:
    """The problem of a name (already stripped) for the field "name"; at most one. `texts`: the
    keys of a missing, a too long and a not allowed name (NAME_TEXTS: of a project or workflow)."""
    missing, too_long, not_allowed = texts
    if not fold(name):
        return [FieldProblem("name", missing)]
    if len(name) > max_length:
        return [FieldProblem("name", too_long, {"max": max_length})]
    if has_control_characters(name):
        return [FieldProblem("name", not_allowed)]
    if len(fold(name)) > max_key_length:
        return [FieldProblem("name", NAME_KEY_TOO_LONG)]
    return []


def description_problems(description: str, *, max_length: int) -> list[FieldProblem]:
    """The problem of a description (its line breaks already text_keys.one_line_break()) for the
    field "description"; it may have more lines."""
    if len(description) > max_length:
        return [FieldProblem("description", DESCRIPTION_TOO_LONG, {"max": max_length})]
    if has_control_characters(description, allowed=LINE_BREAKS):
        return [FieldProblem("description", DESCRIPTION_NOT_ALLOWED)]
    return []


@contextmanager
def not_found_if_gone(db: Session, *rows: tuple[type, int]) -> Iterator[None]:
    """Write in a savepoint. When the write fails because one of `rows` ((model, id)) is gone -
    deleted by another request after the check: a foreign key to it (IntegrityError), an UPDATE
    that matched no row (StaleDataError) - the savepoint is undone and NotFound raised, which is
    what the check would answer now. Any other failure passes through, the savepoint undone too."""
    try:
        with savepoint(db):
            yield
    except (IntegrityError, StaleDataError):
        with db.no_autoflush:
            gone = any(db.scalar(select(model.id).where(model.id == row_id)) is None for model, row_id in rows)
        if gone:
            raise NotFound() from None
        raise


# --- who sees what ------------------------------------------------------------------------------

LIVE_WORKFLOW = Workflow.deleted_at.is_(None)  # not in the trash (design of the trash, T1)


def workflow_condition(viewer: Viewer) -> ColumnElement[bool]:
    """The workflows the viewer may read among those of the projects they see, as a condition on
    Workflow: none in the trash (T1), and for a key limited to a selection only those of its
    projects and its workflows (K2). The one rule every read of workflows (and, later, of their
    runs and insights) goes through, with visible_condition."""
    limit = key_limit_of(viewer)
    if limit is None:
        return LIVE_WORKFLOW
    if not limit.projects and not limit.workflows:
        return false()
    return and_(LIVE_WORKFLOW, or_(Workflow.project_id.in_(sorted(limit.projects)),
                                   Workflow.id.in_(sorted(limit.workflows))))


def shared_condition(viewer: Viewer) -> ColumnElement[bool]:
    """The workflows granted to the viewer, to them or one of their groups (design of roles and
    workflow permissions, W3), as a condition on Workflow; none for a service key, which reads
    through projects only. What the viewer reads of them still goes through workflow_condition."""
    if isinstance(viewer, ServiceKeyViewer):
        return false()
    return exists().where(WorkflowMember.workflow_id == Workflow.id, roles.memberships_of(viewer.id, WorkflowMember))


def selection_condition(viewer: Viewer) -> ColumnElement[bool]:
    """The projects within a key's selection, as a condition on Project (anything for one not limited):
    those chosen, and the homes of the workflows chosen."""
    limit = key_limit_of(viewer)
    if limit is None:
        return true()
    chosen = Project.id.in_(sorted(limit.projects))
    if not limit.workflows:
        return chosen
    home = aliased(Workflow)  # not the Workflow of a query of workflows this condition stands in
    homes = exists().where(home.project_id == Project.id, home.id.in_(sorted(limit.workflows)),
                           home.deleted_at.is_(None))
    return or_(chosen, homes)


def visible_condition(viewer: Viewer, *, include_others_personal: bool) -> ColumnElement[bool]:
    """The projects the viewer sees, as a condition on Project (flowyard.workflows filters its
    queries with it too). include_others_personal: also the personal projects of others, for an
    admin of the instance; for anybody else it changes nothing. A member sees a team
    project through the same rows that give them their role (roles.memberships_of). A key limited
    to a selection sees, within that, only its projects (selection_condition)."""
    return and_(Project.deleted_at.is_(None), _base_condition(viewer, include_others_personal=include_others_personal),
                selection_condition(viewer))


def _base_condition(viewer: Viewer, *, include_others_personal: bool) -> ColumnElement[bool]:
    if isinstance(viewer, ServiceKeyViewer):
        return Project.kind == "team" if roles.reads_projects(viewer) else false()
    own = and_(Project.kind == "personal", Project.owner_user_id == viewer.id)
    if is_admin(viewer):
        return true() if include_others_personal else or_(own, Project.kind == "team")
    member = exists().where(ProjectMember.project_id == Project.id, roles.memberships_of(viewer.id))
    return or_(own, and_(Project.kind == "team", member))


def owned_condition(viewer: Viewer) -> ColumnElement[bool]:
    """The projects the viewer owns, as a condition on Project: their personal project and the team
    projects where they hold the role owner, directly or through a group (a service key owns none)."""
    if isinstance(viewer, ServiceKeyViewer):
        return false()
    owner = exists().where(ProjectMember.project_id == Project.id, ProjectMember.role == "owner",
                           roles.memberships_of(viewer.id))
    return or_(and_(Project.kind == "personal", Project.owner_user_id == viewer.id),
               and_(Project.kind == "team", owner))


def owned_workflow_condition(viewer: Viewer) -> ColumnElement[bool]:
    """The workflows the viewer owns, as a condition on Workflow joined with its Project: those of
    the projects they own (owned_condition) and those granted to them as an owner (W3; Mine)."""
    if isinstance(viewer, ServiceKeyViewer):
        return false()
    granted = exists().where(WorkflowMember.workflow_id == Workflow.id, WorkflowMember.role == "owner",
                             roles.memberships_of(viewer.id, WorkflowMember))
    return or_(owned_condition(viewer), granted)


def _own(project: Project, viewer: Viewer) -> bool:
    """The viewer's own personal project (a service key has none)."""
    user_id = user_id_of(viewer)
    return project.kind == "personal" and user_id is not None and project.owner_user_id == user_id


def _list_position(project: Project, viewer: Viewer) -> tuple:
    """Own personal project first, then the team projects by name, then the personal projects of
    others by their owner's name (folded in Python: users.name sorts differently on the two
    databases), the ones of deleted users last."""
    if project.kind == "team":
        return 1, project.name_key, project.name, project.id
    if _own(project, viewer):
        return 0, "", "", project.id
    if project.owner is None:
        return 3, "", "", project.id
    return 2, fold(project.owner.name), project.owner.name, project.id


def visible_projects(db: Session, viewer: Viewer, *, include_others_personal: bool = False) -> list[Project]:
    """The projects for the viewer's lists, in their order (see _list_position)."""
    found = db.scalars(select(Project).options(joinedload(Project.owner)).where(
        visible_condition(viewer, include_others_personal=include_others_personal)))
    return sorted(found, key=lambda project: _list_position(project, viewer))


def get_visible(db: Session, viewer: Viewer, project_id: int) -> Project:
    """The project, if the viewer may see it (an admin: any, R5); otherwise NotFound."""
    project = None
    if known_id(project_id):
        project = db.scalar(select(Project).options(joinedload(Project.owner)).where(
            Project.id == project_id, visible_condition(viewer, include_others_personal=True)))
    if project is None:
        raise NotFound()
    return project


def label(project: Project, viewer: Viewer) -> str:
    """What the project is called for the viewer, in the language of the request: a team
    project's name, "Personal" for the viewer's own, "Personal: {name}" for another's."""
    if project.kind == "team":
        return project.name
    if _own(project, viewer):
        return i18n.translate(PERSONAL)
    if project.owner is None:
        return i18n.translate(PERSONAL_OF_DELETED_USER)
    return i18n.translate_with(PERSONAL_OF, None, name=project.owner.name)


def counts(db: Session, viewer: Viewer) -> dict[int, int]:
    """{project id: how many workflows it has} for every project the viewer may see (0 included)."""
    return dict(db.execute(select(Project.id, func.count(Workflow.id))
                           .outerjoin(Workflow, and_(Workflow.project_id == Project.id, workflow_condition(viewer)))
                           .where(visible_condition(viewer, include_others_personal=True))
                           .group_by(Project.id)).all())


def workflow_count(db: Session, project_id: int, viewer: Viewer | None = None) -> int:
    """How many workflows one project has (its page and the API; counts() is for lists); for a key
    limited to a selection, how many of them it reads."""
    limit = workflow_condition(viewer) if viewer is not None else LIVE_WORKFLOW
    return db.scalar(select(func.count()).select_from(Workflow).where(Workflow.project_id == project_id, limit))


def visible_colors(db: Session, viewer: Viewer) -> list[str]:
    """The colours of every project the viewer may see, each once, in order (the style sheet of
    the colours, web/project_colors.py): what the pages may draw for them, nothing else."""
    homes = select(Workflow.project_id).where(shared_condition(viewer), workflow_condition(viewer))
    return sorted(set(db.scalars(select(Project.color).distinct().where(or_(
        visible_condition(viewer, include_others_personal=True), Project.id.in_(homes))))))


def suggest_color(db: Session, viewer: Viewer) -> str:
    """The colour a new team project is offered: its hue as far as it can be from those of the team
    projects the viewer sees (project_colors.suggest)."""
    return project_colors.suggest(db.scalars(select(Project.color).where(
        Project.kind == "team", visible_condition(viewer, include_others_personal=False))))


# --- personal projects --------------------------------------------------------------------------

def ensure_personal_project(db: Session, user: User) -> Project:
    """The user's personal project, created when there is none yet. Called where an account is
    created (the first admin's setup, manage.py create-admin, later invitations), in the same
    transaction, so no account is ever without one. Accounts older than migration 0003 got
    theirs from the migration."""
    project = db.scalar(select(Project).where(Project.kind == "personal", Project.owner_user_id == user.id))
    if project is not None:
        return project
    project = Project(kind="personal", owner_user_id=user.id, name="", name_key="", color=PERSONAL_COLOR,
                      description="")
    db.add(project)
    db.flush()
    # Nobody chose to create it, so no actor; whose it is stands in the details.
    audit.record(db, "project.created", target_type="project", target_id=project.id,
                 details={"kind": "personal", "owner_id": user.id})
    return project


# --- team projects ------------------------------------------------------------------------------

def team_name_taken(db: Session, name_key: str, *, except_id: int | None) -> bool:
    """Team names are unique in the whole instance. That "the name exists" tells a member of a project they cannot
    see is accepted (the owner, 3. 12.: keep it as it is, it is no defect)."""
    found = select(Project.id).where(Project.kind == "team", Project.name_key == name_key, Project.deleted_at.is_(None))
    if except_id is not None:
        found = found.where(Project.id != except_id)
    return db.scalar(found.limit(1)) is not None


def _team_problems(db: Session, *, name: str, color: str | None, description: str,
                   project_id: int | None) -> list[FieldProblem]:
    """The problems of a team project's fields; `color` as project_colors.normalize() stores it
    (None: it was no colour)."""
    problems = name_problems(name, max_length=MAX_PROJECT_NAME, max_key_length=MAX_PROJECT_NAME_KEY)
    if not problems and team_name_taken(db, fold(name), except_id=project_id):
        problems.append(FieldProblem("name", NAME_TAKEN))
    if color is None:
        problems.append(FieldProblem("color", COLOR_INVALID))
    problems += description_problems(description, max_length=MAX_PROJECT_DESCRIPTION)
    return problems


def _team_for_owner(db: Session, actor: User, project_id: int, refusal: str) -> Project:
    """The team project an owner of it (an admin of the instance is one of every
    project) is about to change or delete: NotFound for who does not see it, roles.Forbidden for a
    lower role (R4), Invalid (`refusal`) for a personal project."""
    project = get_visible(db, actor, project_id)
    roles.require(db, actor, project, "owner")
    if project.kind != "team":
        raise Invalid([FieldProblem(None, refusal)])
    return project


def create_team(db: Session, actor: User, *, name: str, color: str | None, description: str,
                ip: str | None = None) -> Project:
    """A new team project, by any member of the instance (the owner, 3. 12.; R2 asked an admin before), with its
    founder as its member in the role "owner". `color`: #rgb or #rrggbb in any case, stored as #rrggbb; None: the one
    suggest_color() offers. Never a key: an API write needs a person."""
    name, description = name.strip(), one_line_break(description).strip()
    color = suggest_color(db, actor) if color is None else project_colors.normalize(color)
    problems = _team_problems(db, name=name, color=color, description=description, project_id=None)
    if problems:
        raise Invalid(problems)
    now = utcnow()
    project = Project(kind="team", owner_user_id=actor.id, name=name, name_key=fold(name), color=color,
                      description=description, created_at=now, updated_at=now)
    if not added(db, project):  # another admin took the name meanwhile
        raise Invalid([FieldProblem("name", NAME_TAKEN)])
    db.add(ProjectMember(project_id=project.id, user_id=actor.id, role="owner", added_at=now))
    audit.record(db, "project.created", actor=actor, target_type="project", target_id=project.id,
                 details={"kind": "team", "name": name}, ip=ip)
    db.flush()
    return get_visible(db, actor, project.id)


def update(db: Session, actor: User, project_id: int, *, name: str, color: str, description: str,
           ip: str | None = None) -> Project:
    """Rename a team project or change its color (as create_team() takes it) and description (an
    owner of the project, R4). Records project.renamed and project.updated - each only for what
    changed."""
    project = _team_for_owner(db, actor, project_id, PERSONAL_NOT_CHANGED)
    name, description, color = name.strip(), one_line_break(description).strip(), project_colors.normalize(color)
    problems = _team_problems(db, name=name, color=color, description=description, project_id=project.id)
    if problems:
        raise Invalid(problems)
    old_name = project.name
    changed = [field for field, value in (("color", color), ("description", description))
               if getattr(project, field) != value]
    if name == old_name and not changed:
        return project
    try:
        # The changes go into the savepoint, so a taken name undoes them all.
        with not_found_if_gone(db, (Project, project.id)):
            project.name, project.name_key, project.color, project.description = name, fold(name), color, description
            project.updated_at = utcnow()
            db.flush()
    except IntegrityError:
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None
    if name != old_name:
        audit.record(db, "project.renamed", actor=actor, target_type="project", target_id=project.id,
                     details={"from": old_name, "to": name}, ip=ip)
    if changed:
        audit.record(db, "project.updated", actor=actor, target_type="project", target_id=project.id,
                     details={"changed": changed}, ip=ip)
    return project


def lock_live(db: Session, project_id: int) -> Project:
    """Lock the project against going to the trash until the transaction ends, and read it again:
    NotFound when it is in the trash (or gone). A workflow that comes into a project (made, copied,
    moved, restored) takes this first (design of the trash; review I2). PostgreSQL: FOR SHARE, which
    delete()'s UPDATE waits for (and the other way round, the row read again after it)."""
    begin_writing(db)
    project = db.scalar(select(Project).where(Project.id == project_id).with_for_update(read=True)
                        .execution_options(populate_existing=True))
    if project is None or project.deleted_at is not None:
        raise NotFound()
    return project


def _has_workflows(db: Session, project_id: int) -> bool:
    """Whether a live workflow is in the project (one in the trash does not hold it, T3)."""
    return db.scalar(select(exists().where(Workflow.project_id == project_id, LIVE_WORKFLOW)))


def trash_if_left_empty(db: Session, project_id: int, actor_id: int | None, *, ip: str | None = None) -> bool:
    """A deleted user's personal project (owner_user_id NULL) that holds no live workflow goes to the trash, as an
    empty team project may (the owner, 11. 12. 2026: the empty ones stayed under All projects → Personal for good,
    and a personal project cannot be deleted); one that holds a workflow stays, for it to be moved, and one with a
    credential that others were given: their runs use it. Whether it went."""
    from .credentials import access  # it imports this module

    project = db.get(Project, project_id, populate_existing=True)  # its owner may have gone by ON DELETE just now
    if project is None or project.kind != "personal" or project.owner_user_id is not None \
            or project.deleted_at is not None or _has_workflows(db, project_id) \
            or access.lent(db, None, Project.id == project_id):
        return False
    try:
        _to_the_trash(db, project_id, actor_id)
    except (NotFound, Invalid):  # gone already, or a workflow came into it meanwhile
        return False
    audit.record(db, "project.trashed", actor=None if actor_id is None else db.get(User, actor_id),
                 target_type="project", target_id=project_id,
                 details={"name": project.name, "why": "the personal project of a deleted user, empty"}, ip=ip)
    return True


def _to_the_trash(db: Session, project_id: int, actor_id: int | None) -> None:
    """Mark a project deleted; NotFound when it is already, Invalid when a live workflow is in it: also one put in by a
    request that read the project just before (it waits for this row, or this one for it: lock_live)."""
    with savepoint(db):  # a refusal undoes the move, and the session goes on
        if not db.execute(update_rows(Project).where(Project.id == project_id, Project.deleted_at.is_(None))
                          .values(deleted_at=utcnow(), deleted_by=actor_id)
                          .execution_options(synchronize_session="fetch")).rowcount:
            raise NotFound()
        if _has_workflows(db, project_id):
            raise Invalid([FieldProblem(None, HAS_WORKFLOWS)])


def delete(db: Session, actor: User, project_id: int, *, ip: str | None = None) -> None:
    """Move an empty team project to the trash (an owner of the project, R4; design of the trash,
    T3): nobody sees it any more and its name is free; its members stay for a restore. A workflow
    in the trash does not hold the project; flowyard.trash deletes them with it for good."""
    project = _team_for_owner(db, actor, project_id, PERSONAL_NOT_DELETED)
    _to_the_trash(db, project.id, actor.id)
    audit.record(db, "project.trashed", actor=actor, target_type="project", target_id=project_id,
                 details={"name": project.name}, ip=ip)

