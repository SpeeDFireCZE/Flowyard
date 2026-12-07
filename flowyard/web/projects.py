# SPDX-License-Identifier: AGPL-3.0-or-later
"""The project pages: every project one can open (/projects; an admin also sees the
personal projects of others there, R5), and one project (/projects/{id}): the overview's list
of its workflows, its colour, who sees it and its members. An admin of the instance
creates team projects (R2, R6), an owner of the project changes and deletes one and manages its
members, with forms on these pages.

The page offers what the viewer's role in the project allows (R4, R5 of the design of users and
API keys): a viewer and a runner see the workflows and the members, an editor also creates and
changes workflows, an owner also gets Edit project, Delete project and the forms of the dialog
Members (web/members.py). A form sent anyway by a member with a lower role gets the 403 page, who
does not see the project the 404 page.

Each form goes back with a toast, those of a project's page to its list as it was (they carry its
address, next); the forms of the members with their dialog open again (#members), or to all
projects when the change took the project away from who made it. A refused one shows its problems
at the fields (forms.problems_of: the form calls the domain's fields project_name, project_color
and project_description, so they do not meet the fields of "New workflow" on the same page; the
role of a member is role-<member id>, that of a new one new-role).

The colour field is the browser's own colour picker; the form New project comes with the colour
projects.suggest_color() offers, so not choosing still gives a colour of its own. The pages draw
the colours with the classes of GET /project-colors.css (web/project_colors.py), here too: for a
signed-in user only, as the colours of the projects they see (?v=, the address base.html links,
kept by the browser for a year) or as one colour for the preview of the field (?c=<rrggbb>). It
holds colours and nothing else: no name, no id, nothing of a project one does not see."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import i18n, project_colors, project_members, projects, roles, variables
from ..i18n_keys import N_
from ..models import Project, User
from ..secrets import keys as secrets_keys
from ..text_keys import fold
from . import project_colors as color_sheets
from .base import client_ip, get_db, render, require_csrf, require_user, safe_next
from .forms import NOTHING_CHANGED, Problem, opened_dialog, problems_of
from .members import chosen_member, last_owner, members_context
from .overview import (SIZE_COOKIE, SORT_NAMES, filters_from, list_context, list_fragment, new_workflow_form,
                       project_choices, project_options, remember_size, with_saved)

router = APIRouter()

# The domain's fields of a project -> the fields of the project form.
VARIABLE_TYPES = {"text": N_("Text"), "number": N_("Number"), "boolean": N_("Yes or no"), "json": N_("JSON")}
PROJECT_FIELDS = {"name": "project_name", "color": "project_color", "description": "project_description"}
# The domain's fields of a new member -> the fields of the form Add a member (one choice for both).
NEW_MEMBER_FIELDS = {"user_id": "member", "group_id": "member", "role": "new-role"}
# How long a browser keeps the colours' style sheet at the address of its version (a new colour
# is a new address), and how the preview of one colour and an outdated address are answered.
SHEET_KEPT = "private, max-age=31536000, immutable"
PREVIEW_KEPT = "no-cache"
OUTDATED_KEPT = "no-store"
OWN_PERSONAL = N_("Your workflows; only you and the admins see them.")
OTHERS_PERSONAL = N_("The personal project of {name}; only they and the admins see it.")
ORPHANED_PERSONAL = N_("Its owner's account was deleted; only the admins see it.")
TEAM = N_("Team project")


def subtitle(project: Project, viewer: User) -> str:
    """What the head of the project's page says before the number of members: who sees it (a
    personal project: its owner and the admins), or its description (a team project)."""
    if project.kind == "team":
        return project.description or i18n.translate(TEAM)
    if project.owner_user_id == viewer.id:
        return i18n.translate(OWN_PERSONAL)
    if project.owner is None:
        return i18n.translate(ORPHANED_PERSONAL)
    return i18n.translate_with(OTHERS_PERSONAL, None, name=project.owner.name)


def project_form(project: Project | None, typed: Mapping[str, str] | None = None, *,
                 offered: str = "") -> dict[str, str]:
    """The values of the project form: what was typed after a refusal (a colour as it is stored,
    none when it was no colour), else the project's own (a new project: `offered`, the colour
    projects.suggest_color() offers)."""
    if typed is not None:
        return {**typed, "project_color": project_colors.normalize(typed.get("project_color", "")) or ""}
    if project is None:
        return {"project_name": "", "project_color": offered, "project_description": ""}
    return {"project_name": project.name, "project_color": project.color, "project_description": project.description}


def _came_from(project_id: int, back: str) -> tuple[str, dict[str, str]]:
    """The address of the list the project's form came from (`back`, the form's next: only the
    project's own page counts) and the parameters of that list."""
    own = f"/projects/{project_id}"
    parts = urlsplit(safe_next(back))
    if parts.path != own:
        return own, {}
    params = {key: value for key, value in parse_qsl(parts.query) if key not in ("fragment", "saved")}
    return urlunsplit(("", "", own, urlencode(params), "")), params


def _details(project: Project) -> tuple[str, str, str]:
    """What the form Edit project changes, as stored: a save that leaves it as it was changed nothing."""
    return project.name, project.color, project.description


def _summary(project: Project, viewer: User, counts: Mapping[int, int]) -> dict[str, Any]:
    return {"href": f"/projects/{project.id}", "label": projects.label(project, viewer), "color": project.color,
            "description": project.description, "count": counts.get(project.id, 0)}


PROJECT_KINDS_SHOWN = ("team", "personal")


def _matching(found: list[Project], viewer: User, text: str, kind: str) -> list[Project]:
    """The projects whose name (as shown) or description holds `text` (folded: any case and accents), of `kind`
    (the owner, 3. 12.: search and filters on All projects)."""
    wanted = fold(text.strip())
    return [project for project in found
            if (kind not in PROJECT_KINDS_SHOWN or project.kind == kind)
            and (not wanted or wanted in fold(projects.label(project, viewer)) or wanted in fold(project.description or ""))]


def projects_page(request: Request, db: Session, viewer: User, *, problems: list[Problem] | None = None,
                  typed: Mapping[str, str] | None = None, status_code: int = 200) -> Response:
    search = {"q": request.query_params.get("q", "")[:200], "kind": request.query_params.get("kind", "")}
    found = _matching(projects.visible_projects(db, viewer, include_others_personal=True), viewer,
                      text=search["q"], kind=search["kind"])
    counts = projects.counts(db, viewer)
    others = [project for project in found if project.kind == "personal" and project.owner_user_id != viewer.id]
    return render(request, "projects.html", {
        "section": "projects", "here": "/projects", "may_create": True,  # every member (the owner, 3. 12.)
        "mine": [_summary(project, viewer, counts) for project in found if project not in others],
        "others": [_summary(project, viewer, counts) for project in others],
        "form": project_form(None, typed, offered=projects.suggest_color(db, viewer)), "problems": problems or [],
        "open_form": "new" if problems else None, "search": search,
        "kinds": [("", i18n.translate(N_("Every kind"))), ("team", i18n.translate(N_("Team projects"))),
                  ("personal", i18n.translate(N_("Personal projects")))],
    }, status_code)


def project_page(request: Request, db: Session, viewer: User, project_id: int, params: Mapping[str, str], *,
                 problems: list[Problem] | None = None, open_form: str | None = None,
                 typed_new: Mapping[str, str] | None = None, typed_project: Mapping[str, str] | None = None,
                 typed_member: Mapping[str, str] | None = None, typed_variable: Mapping[str, str] | None = None,
                 status_code: int = 200) -> Response:
    """A project's page with its list as `params` (the address) filter it; after a refused form
    (`open_form`: new, edit, delete or members) with that form open and what was typed. What it
    offers follows the viewer's role in the project."""
    project = projects.get_visible(db, viewer, project_id)
    role = roles.effective_role(db, viewer, project)
    may_edit = roles.at_least(role, "editor")
    filters = filters_from(params, project_id=project.id, remembered=request.cookies.get(SIZE_COOKIE))
    path = f"/projects/{project.id}"
    listing = list_context(db, viewer, filters, path=path, in_project=True, may_create=may_edit)
    if params.get("fragment") == "list" and not problems:
        return list_fragment(request, listing)
    choices = project_choices(db, viewer, project) if may_edit else []
    return render(request, "project.html", {
        "section": "project", "current_project_id": project.id, "project": project, "here": listing["here"],
        "label": projects.label(project, viewer), "subtitle": subtitle(project, viewer),
        "may_edit": may_edit, "may_change": project.kind == "team" and role == "owner",
        "project_secret_key": secrets_keys.key_of(db, project) if may_edit else None,  # plan 24
        # the dialog Variables (plan 36): every member reads, an editor makes; a row says whether it may change
        "variables": variables.list(db, viewer, project.id), "typed_variable": typed_variable or {},
        "variable_types": [(kind, VARIABLE_TYPES[kind]) for kind in variables.TYPES],
        "members": members_context(db, viewer, project, role, typed=typed_member,
                                   choices_address=None if params.get("members") == "1"
                                   else with_members(listing["here"]) + "#members"),
        "workflow_count": projects.workflow_count(db, project.id),
        "filters": filters, "listing": listing, "sort_names": SORT_NAMES, "tags": listing["tags"],
        "new": new_workflow_form(viewer, choices, preselected=project, typed=typed_new) if may_edit else None,
        "move_options": project_options(choices if may_edit else project_choices(db, viewer, project), viewer),
        # Move and Delete of its rows: an owner's (W2), the project's or, by a grant, one workflow's.
        "may_manage_rows": roles.at_least(role, "owner") or roles.owns_a_workflow_in(db, viewer, project.id),
        "form": project_form(project, typed_project), "problems": problems or [], "open_form": open_form,
    }, status_code)


@router.get("/projects")
def all_projects(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    return projects_page(request, db, user)


@router.get("/projects/{project_id}")
def one_project(request: Request, project_id: int, user: User = Depends(require_user),
                db: Session = Depends(get_db)) -> Response:
    return remember_size(request, project_page(request, db, user, project_id, request.query_params))


@router.get(color_sheets.SHEET_PATH)
def project_colors_sheet(version: str = Query("", alias="v"), color: str | None = Query(None, alias="c"),
                         user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """The colours' style sheet: one colour (?c=<rrggbb> or <rgb>, any case; 404 for what is no
    colour), else those of every project the user sees, kept long only at the address of its
    version (?v=); an outdated one gets the colours of now, not kept."""
    if color is not None:
        stored = project_colors.normalize(f"#{color}") if color[:1] != "#" else None
        if stored is None:
            raise StarletteHTTPException(404)
        return Response(color_sheets.stylesheet([stored]), media_type="text/css",
                        headers={"Cache-Control": PREVIEW_KEPT})
    css = color_sheets.stylesheet(projects.visible_colors(db, user))
    kept = SHEET_KEPT if version == color_sheets.version(css) else OUTDATED_KEPT
    return Response(css, media_type="text/css", headers={"Cache-Control": kept})


@router.post("/projects")
def create_project(request: Request, _csrf: None = Depends(require_csrf), project_name: str = Form(""),
                   project_color: str = Form(""), project_description: str = Form(""),
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    typed = {"project_name": project_name, "project_color": project_color, "project_description": project_description}
    try:
        created = projects.create_team(db, user, name=project_name, color=project_color,
                                       description=project_description, ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return projects_page(request, db, user, problems=problems_of(refused, PROJECT_FIELDS), typed=typed,
                             status_code=422)
    db.commit()
    return RedirectResponse(f"/projects/{created.id}?saved=project_created", status_code=303)


@router.post("/projects/{project_id}")
def save_project(request: Request, project_id: int, _csrf: None = Depends(require_csrf), project_name: str = Form(""),
                 project_color: str = Form(""), project_description: str = Form(""),
                 next: str = Form(""),  # noqa: A002 - the form's field
                 user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """Back to the project's list as it was (`next`), with the toast."""
    typed = {"project_name": project_name, "project_color": project_color, "project_description": project_description}
    back, params = _came_from(project_id, next)
    before = _details(projects.get_visible(db, user, project_id))
    try:
        saved = projects.update(db, user, project_id, name=project_name, color=project_color,
                                description=project_description, ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return project_page(request, db, user, project_id, params, problems=problems_of(refused, PROJECT_FIELDS),
                            open_form="edit", typed_project=typed, status_code=422)
    db.commit()
    code = "project_saved" if _details(saved) != before else NOTHING_CHANGED
    return RedirectResponse(with_saved(back, code), status_code=303)


@router.post("/projects/{project_id}/delete")
def delete_project(request: Request, project_id: int, _csrf: None = Depends(require_csrf),
                   next: str = Form(""),  # noqa: A002 - the form's field
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """To all projects; a refusal shows the project's list as it was (`next`)."""
    try:
        projects.delete(db, user, project_id, ip=client_ip(request))
    except projects.Invalid as refused:
        db.rollback()
        return project_page(request, db, user, project_id, _came_from(project_id, next)[1],
                            problems=problems_of(refused, PROJECT_FIELDS), open_form="delete", status_code=422)
    db.commit()
    return RedirectResponse("/projects?saved=project_deleted", status_code=303)


# --- the members ----------------------------------------------------------------------------------

def with_members(address: str) -> str:
    """The address with ?members=1: the dialog Members with its choice of New member."""
    parts = urlsplit(address)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "members"]
    return urlunsplit(parts._replace(query=urlencode([*query, ("members", "1")])))


def _back_to_members(db: Session, user: User, project_id: int, back: str, code: str) -> RedirectResponse:
    """To the project's list as it was, with its toast and the dialog Members open again; to all
    projects when the change took the project away from who made it (they left it)."""
    try:
        projects.get_visible(db, user, project_id)
    except projects.NotFound:
        return RedirectResponse("/projects?saved=project_left", status_code=303)
    return RedirectResponse(with_saved(with_members(back), code) + "#members", status_code=303)


def _refused_members(request: Request, db: Session, user: User, project_id: int, params: Mapping[str, str],
                     problems: list[Problem], typed: Mapping[str, str] | None = None) -> Response:
    """The project's page again, with the dialog Members open at the problem's field. The last
    owner's row has no choice of the role (web/members.py), so a problem there (R6, a change sent
    anyway) stands in the summary, with the dialog closed."""
    db.rollback()
    kept = last_owner(db, project_id)
    problems = [Problem(problem.message, None, problem.values) if kept is not None and problem.field == f"role-{kept}"
                else problem for problem in problems]
    return project_page(request, db, user, project_id, params, problems=problems,
                        open_form=opened_dialog("members", problems), typed_member=typed, status_code=422)


@router.post("/projects/{project_id}/members")
def add_member(request: Request, project_id: int, _csrf: None = Depends(require_csrf), member: str = Form(""),
               role: str = Form(""), next: str = Form(""),  # noqa: A002 - the form's field
               user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """A person or a group ("user-<id>", "group-<id>") as a new member in `role`."""
    back, params = _came_from(project_id, next)
    try:
        project_members.add(db, user, project_id, role=role, ip=client_ip(request), **chosen_member(member))
    except projects.Invalid as refused:
        return _refused_members(request, db, user, project_id, params, problems_of(refused, NEW_MEMBER_FIELDS),
                                {"member": member, "role": role})
    db.commit()
    return _back_to_members(db, user, project_id, back, "project_member_added")


@router.post("/projects/{project_id}/members/{member_id}")
def change_member(request: Request, project_id: int, member_id: int, _csrf: None = Depends(require_csrf),
                  role: str = Form(""), next: str = Form(""),  # noqa: A002 - the form's field
                  user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """Another role for a member; the same one changes nothing and says so."""
    back, params = _came_from(project_id, next)
    before = {member.id: member.role for member in project_members.list(db, user, project_id)}
    try:
        changed = project_members.change_role(db, user, project_id, member_id, role, ip=client_ip(request))
    except projects.Invalid as refused:
        return _refused_members(request, db, user, project_id, params,
                                problems_of(refused, {"role": f"role-{member_id}"}))
    db.commit()
    code = NOTHING_CHANGED if before.get(member_id) == changed.role else "project_member_role_changed"
    return _back_to_members(db, user, project_id, back, code)


@router.post("/projects/{project_id}/members/{member_id}/remove")
def remove_member(request: Request, project_id: int, member_id: int, _csrf: None = Depends(require_csrf),
                  next: str = Form(""),  # noqa: A002 - the form's field
                  user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """A member out of the project. The last owner stays: the problem stands at the role of that
    member in the dialog Members, or in the summary when that member is the last owner now."""
    back, params = _came_from(project_id, next)
    try:
        project_members.remove(db, user, project_id, member_id, ip=client_ip(request))
    except projects.Invalid as refused:
        problems = [Problem(problem.message, problem.field or f"role-{member_id}", problem.values)
                    for problem in problems_of(refused)]
        return _refused_members(request, db, user, project_id, params, problems)
    db.commit()
    return _back_to_members(db, user, project_id, back, "project_member_removed")
