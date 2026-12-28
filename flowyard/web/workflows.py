# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page of one workflow (/workflows/{id}) and the changes of workflows from the pages: a new
one (from the overview or a project's page), its details and tags, a copy, a move to another
project and deleting it. A workflow is visible with its project, or by a grant of its own
(flowyard.workflows); one somebody may not see, or one deleted meanwhile, is the 404 page, and a
change their role on it does not allow the 403 page. The page offers only what that role allows: a
viewer reads the details, a runner also runs it, an editor also changes and copies it, an owner
also deletes it and moves it to a project where they are at least an editor.

Every change is a POST form with its CSRF token. A change made from a list carries the list's
address (`next`, only a path on this site), so the answer goes back to the list as it was, with a
toast; app.js keeps the place on the page. A refused change draws its page again, the problems at
the fields and what was typed kept."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import (authors, definitions, i18n, instance_settings, projects, roles, strict_json, workflow_files, workflow_members,
                workflows)
from ..i18n_keys import N_, Nn_
from ..projects import FieldProblem
from ..runs import service as runs_service
from ..models import MAX_WORKFLOW_DESCRIPTION, User, Workflow
from ..models.workflows import PATH_KINDS
from ..secrets import keys as secrets_keys
from ..whole_numbers import WHOLE_NUMBER, whole
from . import insights as insights_pages
from .api import workflow_files as workflow_file_routes
from .base import DB, client_ip, render, require_csrf, require_user, safe_next
from .forms import NOTHING_CHANGED, Problem, opened_dialog, problems_of
from . import editor
from .members import NEW_MEMBER_FIELDS, chosen_member, workflow_members_context
from .overview import (SIZE_COOKIE, filters_from, number, overview_page, project_choices, project_options,
                       relative_time, with_saved)
from .projects import project_page
from .runs import runs_context

router = APIRouter()

PROJECT_PAGE = re.compile(r"/projects/([0-9]+)")


def workflow_page(request: Request, db: Session, viewer: User, workflow_id: int, *,
                  problems: list[Problem] | None = None, typed: Mapping[str, str] | None = None,
                  open_form: str | None = None, typed_member: Mapping[str, str] | None = None,
                  status_code: int = 200) -> Response:
    workflow = workflows.get_visible(db, viewer, workflow_id)
    role = roles.workflow_role(db, viewer, workflow)
    # An editor changes the workflow, an editor of its project copies it, its owner moves and
    # deletes it (design of roles and workflow permissions, W2, W3).
    may_edit, may_manage = roles.at_least(role, "editor"), roles.at_least(role, "owner")
    project_role = roles.effective_role(db, viewer, workflow.project)
    may_copy = roles.at_least(project_role, "editor")
    tags = ", ".join(tag.name for tag in workflow.tags)
    runs, zone = runs_context(request, db, viewer, workflow), instance_settings.time_zone(db)
    return render(request, "workflow.html", {
        "section": "workflow", "workflow": workflow, "here": f"/workflows/{workflow.id}", "may_edit": may_edit,
        "author_gone": authors.needing_of(db, workflow),  # plan 82: it asks to be saved again
        "workflow_secret_key": secrets_keys.shown(db, workflow) if may_edit else None,  # plan 24
        "may_copy": may_copy, "may_manage": may_manage, "open_form": open_form,
        "run_choices": _run_choices(workflow),
        # Somebody granted the workflow alone sees its project as a name, not a link to a 404 (W3).
        "project_visible": project_role is not None,
        "permissions": workflow_members_context(
            db, viewer, workflow, typed=typed_member,
            choices_address=None if request.query_params.get("permissions") == "1"
            else f"/workflows/{workflow.id}?permissions=1#permissions"),
        "editor_built": editor.built(),
        "project_label": projects.label(workflow.project, viewer),
        "uat": workflow.uat_version.number if workflow.uat_version else None,
        "production": workflow.production_version.number if workflow.production_version else None,
        "created": _by(relative_time(workflow.created_at, zone), workflow.created_by_user),
        "updated": _by(relative_time(workflow.updated_at, zone), workflow.updated_by_user),
        "form": dict(typed) if typed is not None else {"name": workflow.name, "description": workflow.description,
                                                       "tags": tags,
                                                       "time_saved_minutes": str(workflow.time_saved_minutes),
                                                       **_files_form(workflow.files_kept_hours)},
        "files_said": _files_said(workflow.files_kept_hours), "run_days": instance_settings.run_keep_days(db),
        "time_saved": insights_pages.minutes_text(workflow.time_saved_minutes),
        "move_options": project_options(project_choices(db, viewer, workflow.project), viewer) if may_manage else [],
        "max_description": MAX_WORKFLOW_DESCRIPTION, "problems": problems or [], "runs": runs,
    }, status_code)


def _run_choices(workflow: Workflow) -> dict[str, Any]:
    """What Run on the workflow's page may start (plan 28; the owner, 30. 11.): "uat" and "production" when their
    version has a start Run can start; "listen", UAT's only start when it is a Webhook (Run opens the editor
    listening on its test address, never a made-up call; plan 19); "by_address", production started only by its
    Webhook's address."""
    uat, production = (runs_service.triggers_of(version.definition) if version else []
                       for version in (workflow.uat_version, workflow.production_version))
    # the editor listens on a Webhook's or a Form's test address, never on Jira's: its UAT runs its sample (review of
    # plans 69-73)
    listen = uat[0]["id"] if len(uat) == 1 and uat[0]["type"] in ("webhookTrigger", "formTrigger") else None
    by_hand = any(node["type"] in runs_service.HAND_STARTS for node in production)  # never a made-up item there
    by_address = not by_hand and any(node["type"] in PATH_KINDS for node in production)
    return {"uat": bool(uat) and listen is None, "listen": listen, "production": by_hand, "by_address": by_address}


def _by(when: str, who: User | None) -> str:
    return f"{when}, {who.name}" if who else when


def _details(workflow: Workflow) -> tuple:
    """What the card Details changes, as stored: a save that leaves it as it was changed nothing."""
    return workflow.name, workflow.description, sorted(tag.name_key for tag in workflow.tags), \
        workflow.time_saved_minutes, workflow.files_kept_hours


FILES_UNITS = {"hours": 1, "days": 24}  # of the time the files of runs stay (plan 90), each in hours
FILES_WITHOUT_TIME = {"run": None, "end": 0, None: workflows.KEEP}  # what is chosen without one; None: a page that does not have it


def _files_form(hours: int | None) -> dict[str, str]:
    """How long the files stay, as the card Details has it: with the run, to its end, or a time after it."""
    if not hours:
        return {"files_kept": "run" if hours is None else "end", "files_time": "", "files_unit": "days"}
    unit = "hours" if hours % FILES_UNITS["days"] else "days"
    return {"files_kept": "time", "files_time": str(hours // FILES_UNITS[unit]), "files_unit": unit}


def _files_hours(typed: Mapping[str, str | None]) -> tuple[int | None, list[FieldProblem]]:
    """(the same in hours as it was typed; workflows.KEEP from a page that does not have it, what is wrong with it)."""
    kept = typed["files_kept"]
    if kept in FILES_WITHOUT_TIME:
        return FILES_WITHOUT_TIME[kept], []
    unit = FILES_UNITS.get(str(typed["files_unit"]))
    if kept != "time" or unit is None:
        return workflows.KEEP, [FieldProblem("files_kept" if unit else "files_time", definitions.BAD_VALUE)]
    allowed = (1, workflows.FILES_KEPT_RANGE[1] // unit)
    count = whole(typed["files_time"], *allowed)
    if count is None:
        return workflows.KEEP, [FieldProblem("files_time", WHOLE_NUMBER, {"low": allowed[0], "high": allowed[1]})]
    return count * unit, []


def _files_said(hours: int | None) -> str:
    form = _files_form(hours)
    if form["files_kept"] != "time":
        return i18n.translate(N_("As long as the run") if hours is None else N_("Until the run ends"))
    count = int(form["files_time"])
    if form["files_unit"] == "hours":
        return i18n.translate_plural(Nn_("{count} hour after the run ended"), count)
    return i18n.translate_plural(Nn_("{count} day after the run ended"), count)


def _refused_new(request: Request, db: Session, viewer: User, back: str, problems: list[Problem],
                 typed: Mapping[str, str], open_form: str = "new") -> Response:
    """The page the form "New workflow" came from (`back`: the overview or a project's page, with
    its list as it was), drawn again with the form open. A project's page has the form only for an
    editor of the project (and only who sees it), so a post from anybody else (a forged `next`)
    gets the overview, whose form is always there for the problems to point at."""
    parts = urlsplit(back)
    params = dict(parse_qsl(parts.query))
    found = PROJECT_PAGE.fullmatch(parts.path)
    project_id = number(found.group(1)) if found else None
    if project_id is not None and _may_create_in(db, viewer, project_id):
        return project_page(request, db, viewer, project_id, params, problems=problems, open_form=open_form,
                            typed_new=typed, status_code=422)
    return overview_page(request, db, viewer, filters_from(params, may_choose_mine=projects.is_admin(viewer),
                                                           remembered=request.cookies.get(SIZE_COOKIE)),
                         problems=problems, typed=typed, status_code=422, open_form=open_form)


def _may_create_in(db: Session, viewer: User, project_id: int) -> bool:
    """Whether the project's page offers the viewer "New workflow": they see it and edit there."""
    try:
        project = projects.get_visible(db, viewer, project_id)
    except projects.NotFound:
        return False
    return roles.at_least(roles.effective_role(db, viewer, project), "editor")


@router.get("/workflows/{workflow_id}")
def one_workflow(request: Request, workflow_id: int, user: User = Depends(require_user),
                 db: Session = DB) -> Response:
    return workflow_page(request, db, user, workflow_id)


@router.post("/workflows")
def create_workflow(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""),
                    project_id: str = Form(""), next: str = Form(""),  # noqa: A002 - the form's field
                    user: User = Depends(require_user), db: Session = DB) -> Response:
    """A new workflow in the chosen project (none chosen: the personal one, R1)."""
    back = safe_next(next)
    target = number(project_id)
    if project_id and target is None:
        raise projects.NotFound()
    try:
        workflows.create(db, user, name=name, project_id=target, ip=client_ip(request))
    except workflows.Invalid as refused:
        db.rollback()
        return _refused_new(request, db, user, back, problems_of(refused),
                            {"name": name, "project_id": project_id})
    db.commit()
    return RedirectResponse(with_saved(back, "workflow_created"), status_code=303)


@router.get("/workflows/{workflow_id}/export")
def export_workflow(request: Request, workflow_id: int, structure_only: str = "1", user: User = Depends(require_user),
                    db: Session = DB) -> Response:
    """The workflow as a file to download (plan 58): only its structure, or with its steps' settings."""
    return workflow_file_routes.export_answer(db, user, workflow_id, structure_only != "0", client_ip(request))


@router.post("/workflows/import")
def import_workflow(request: Request, _csrf: None = Depends(require_csrf), file: UploadFile | None = File(None),
                    project_id: str = Form(""), next: str = Form(""),  # noqa: A002 - the form's field
                    name: str = Form(""), user: User = Depends(require_user), db: Session = DB) -> Response:
    """A workflow from a file (plan 58), into the chosen project, saved to UAT: the editor opens on it. Its name is
    the one asked at the import (the owner, 7. 12.), else the file's."""
    back, target = safe_next(next), number(project_id)
    if project_id and target is None:
        raise projects.NotFound()
    try:
        try:
            data = strict_json.loads(file.file.read() if file is not None else b"")
        except ValueError:  # UnicodeDecodeError too; a request's body is 2 MB at most (web/body_limit.py)
            raise workflows.Invalid([FieldProblem("file", workflow_files.NOT_A_FILE)]) from None
        made = workflow_file_routes.imported(db, user, target, data, client_ip(request), name=name)
    except workflows.Invalid as refused:
        db.rollback()
        at_fields = {"file": "import-file", "name": "import-name", "project_id": "import-project"}  # the dialog's own
        return _refused_new(request, db, user, back, problems_of(refused, at_fields), {"project_id": project_id, "name": name},
                            "import")
    db.commit()
    return RedirectResponse(f"/workflows/{made}/editor", status_code=303)


@router.post("/workflows/{workflow_id}")
def save_workflow(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf), name: str = Form(""),
                  description: str = Form(""), tags: str = Form(""), time_saved_minutes: str | None = Form(None),
                  files_kept: str | None = Form(None), files_time: str = Form(""), files_unit: str = Form(""),
                  user: User = Depends(require_user), db: Session = DB) -> Response:
    """The details: name, description, the tags as text separated by commas, the minutes a run
    saves (left out: kept; empty: 0; anything but a whole number in its range: refused at it) and how long the files of its
    runs stay (left out: as it was)."""
    files = {"files_kept": files_kept, "files_time": files_time, "files_unit": files_unit}
    hours, wrong = _files_hours(files)
    before = _details(workflows.get_visible(db, user, workflow_id))
    if time_saved_minutes is None:
        minutes = None
    elif not time_saved_minutes.strip():
        minutes = 0
    else:
        minutes = number(time_saved_minutes.strip())
        if minutes is None:
            minutes = -1  # not a whole number: refused at its field as one out of the range
    try:
        saved = workflows.update(db, user, workflow_id, name=name, description=description, tags=tags.split(","),
                                 time_saved_minutes=minutes, files_kept_hours=hours, also=wrong, ip=client_ip(request))
    except workflows.Invalid as refused:
        db.rollback()
        return workflow_page(request, db, user, workflow_id, problems=problems_of(refused),
                             typed={"name": name, "description": description, "tags": tags,
                                    "time_saved_minutes": time_saved_minutes or "", **files}, status_code=422)
    db.commit()
    code = "workflow_saved" if _details(saved) != before else NOTHING_CHANGED
    return RedirectResponse(f"/workflows/{workflow_id}?saved={code}", status_code=303)


@router.post("/workflows/{workflow_id}/switches")
def save_switches(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf), uat: str = Form(""),
                  production: str = Form(""), user: User = Depends(require_user),
                  db: Session = DB) -> Response:
    """The switches of its environments (design of runs, B4): a tick box each, sent together."""
    try:
        workflows.switch(db, user, workflow_id, uat=uat == "on", production=production == "on", ip=client_ip(request))
    except workflows.Invalid as refused:
        db.rollback()
        return workflow_page(request, db, user, workflow_id, problems=problems_of(refused), status_code=422)
    db.commit()
    return RedirectResponse(f"/workflows/{workflow_id}?saved=switches_saved#versions-title", status_code=303)


@router.post("/workflows/{workflow_id}/duplicate")
def duplicate_workflow(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf),
                       next: str = Form(""),  # noqa: A002 - the form's field
                       user: User = Depends(require_user), db: Session = DB) -> Response:
    """From a list (`next`: its address) back to the list; from the workflow's page to the copy's,
    where one goes on working on it."""
    copied = workflows.duplicate(db, user, workflow_id, ip=client_ip(request))
    db.commit()
    back = safe_next(next) if next else f"/workflows/{copied.id}"
    return RedirectResponse(with_saved(back, "workflow_duplicated"), status_code=303)


@router.post("/workflows/{workflow_id}/move")
def move_workflow(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf),
                  project_id: str = Form(""), next: str = Form(""),  # noqa: A002 - the form's field
                  user: User = Depends(require_user), db: Session = DB) -> Response:
    """From a list (`next`: its address) back to the list, from the workflow's page back to it."""
    target = number(project_id)
    if target is None:
        raise projects.NotFound()
    moved = workflows.get_visible(db, user, workflow_id).project_id != target  # its own: nothing changes
    workflows.move(db, user, workflow_id, target, ip=client_ip(request))
    db.commit()
    back = safe_next(next) if next else f"/workflows/{workflow_id}"
    return RedirectResponse(with_saved(back, "workflow_moved" if moved else NOTHING_CHANGED), status_code=303)


@router.post("/workflows/{workflow_id}/delete")
def delete_workflow(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf),
                    next: str = Form(""),  # noqa: A002 - the form's field
                    user: User = Depends(require_user), db: Session = DB) -> Response:
    """From a list (`next`: its address) back to the list; from the workflow's page, whose page
    is gone then, to its project."""
    project = workflows.get_visible(db, user, workflow_id).project
    # Somebody granted the workflow alone does not see its project: back to the overview then.
    home = f"/projects/{project.id}" if roles.effective_role(db, user, project) is not None else "/"
    workflows.delete(db, user, workflow_id, ip=client_ip(request))
    db.commit()
    back = safe_next(next) if next else home
    return RedirectResponse(with_saved(back, "workflow_deleted"), status_code=303)


# --- who else may use it (design of roles and workflow permissions, W3, W4) --------------------------

def _back_to_permissions(workflow_id: int, code: str) -> RedirectResponse:
    return RedirectResponse(f"/workflows/{workflow_id}?permissions=1&saved={code}#permissions", status_code=303)


def _refused_grant(request: Request, db: Session, user: User, workflow_id: int, problems: list[Problem],
                   typed: Mapping[str, str] | None = None) -> Response:
    """The workflow's page again, with the dialog Permissions open at the problem's field."""
    db.rollback()
    return workflow_page(request, db, user, workflow_id, problems=problems,
                         open_form=opened_dialog("permissions", problems), typed_member=typed, status_code=422)


@router.post("/workflows/{workflow_id}/members")
def add_workflow_member(request: Request, workflow_id: int, _csrf: None = Depends(require_csrf),
                        member: str = Form(""), role: str = Form(""), user: User = Depends(require_user),
                        db: Session = DB) -> Response:
    """A person or a group ("user-<id>", "group-<id>") granted the workflow in `role`."""
    try:
        workflow_members.add(db, user, workflow_id, role=role, ip=client_ip(request), **chosen_member(member))
    except projects.Invalid as refused:
        return _refused_grant(request, db, user, workflow_id, problems_of(refused, NEW_MEMBER_FIELDS),
                              {"member": member, "role": role})
    db.commit()
    return _back_to_permissions(workflow_id, "workflow_member_added")


@router.post("/workflows/{workflow_id}/members/{member_id}")
def change_workflow_member(request: Request, workflow_id: int, member_id: int, _csrf: None = Depends(require_csrf),
                           role: str = Form(""), user: User = Depends(require_user),
                           db: Session = DB) -> Response:
    """Another role for one granted the workflow; the same one changes nothing and says so."""
    before = {member.id: member.role for member in workflow_members.list(db, user, workflow_id)}
    try:
        changed = workflow_members.change_role(db, user, workflow_id, member_id, role, ip=client_ip(request))
    except projects.Invalid as refused:
        return _refused_grant(request, db, user, workflow_id, problems_of(refused, {"role": f"role-{member_id}"}))
    db.commit()
    code = NOTHING_CHANGED if before.get(member_id) == changed.role else "workflow_member_role_changed"
    return _back_to_permissions(workflow_id, code)


@router.post("/workflows/{workflow_id}/members/{member_id}/remove")
def remove_workflow_member(request: Request, workflow_id: int, member_id: int, _csrf: None = Depends(require_csrf),
                           user: User = Depends(require_user), db: Session = DB) -> Response:
    """Take a grant off the workflow. Taking one's own makes the workflow vanish for who has no
    other role on it: then the overview."""
    workflow_members.remove(db, user, workflow_id, member_id, ip=client_ip(request))
    db.commit()
    try:
        workflows.get_visible(db, user, workflow_id)
    except projects.NotFound:
        return RedirectResponse("/?saved=workflow_member_removed", status_code=303)
    return _back_to_permissions(workflow_id, "workflow_member_removed")
