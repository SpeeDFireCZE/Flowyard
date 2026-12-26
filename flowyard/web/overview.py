# SPDX-License-Identifier: AGPL-3.0-or-later
"""The overview (/), Flowyard's start page: every workflow of the projects in the user's lists
(an owner's or admin's own personal project and the team projects, R5), with a search in the names
and tags, a project, a tag, the order and pages of PAGE_SIZE (workflows.list_visible).

What it shares with a project's page (web/projects.py) is here too: the filters read from the
address, leniently where the API is strict (an unknown order is the default one, a page that is no
number is the first, one past the end the last); the list itself (templates/_workflow_list.html),
which ?fragment=list answers alone, for static/js/overview.js to put in place while somebody
filters; and the dialogs "New workflow" and, for the rows, "Move to project" and "Delete
workflow". Without JavaScript the filters are a GET form with the button "Filter". A visitor goes
to the setup or to sign-in.

What a page offers follows the viewer's role in each project (R4, R5 of the design of users and
API keys): a row of a project where they are at least an editor duplicates, moves and deletes its
workflow, any other row only opens it; "New workflow" and "Move to project" offer only the projects
where they are at least an editor, the project filter every project they see."""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import datetime, tzinfo
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import accounts, authors, i18n, instance_settings, projects, roles, workflows
from ..i18n_keys import N_
from ..models import Project, User, Workflow, utcnow
from ..text_keys import fold
from ..whole_numbers import whole
from .base import SESSION_REQUIRED, DB, KeyRefused, cookie_secure, render, through_key
from .forms import Problem

router = APIRouter()

SORT_NAMES = {"updated": N_("Last updated"), "name": N_("By name"), "created": N_("Newest")}
LIST_TEMPLATE = "_workflow_list.html"
# The pages of the list (plan 50; the owner, 5. 12.): a size chosen at the bottom, in the address (per) and
# remembered by the browser; anything else is the default.
LIST_SIZES = (5, 10, 25, 50, 100)
DEFAULT_LIST_SIZE = 10
SIZE_COOKIE = "flowyard_list_size"
SIZE_COOKIE_AGE = 365 * 24 * 3600

JUST_NOW = N_("just now")
MINUTES_AGO = N_("{count} min ago")
HOURS_AGO = N_("{count} h ago")
YESTERDAY = N_("yesterday")
ON_DATE = N_("on {date}")
DATE = N_("{year}-{month:02d}-{day:02d}#a date")
UPDATED_BY = N_("Updated {when}, {name}")
UPDATED = N_("Updated {when}")


# --- the address ----------------------------------------------------------------------------------

# The most digits a number of an address or a form has: more than any id or page needs, far fewer
# than Python refuses to turn into a number (4300).
MAX_DIGITS = 10


def number(value: str | None) -> int | None:
    """A whole number written with digits only ("12"), at most MAX_DIGITS of them; None for anything
    else ("", "-3", "x", thousands of digits)."""
    return whole(value, 0, 10**MAX_DIGITS - 1)


def list_size(params: Mapping[str, str], remembered: str | None = None) -> int:
    """The size of the list's pages: the address's (per), else the browser's (the cookie), if offered; else the
    default."""
    for value in (params.get("per"), remembered):
        size = number(value)
        if size in LIST_SIZES:
            return size
    return DEFAULT_LIST_SIZE


def filters_from(params: Mapping[str, str], *, project_id: int | None = None, may_choose_mine: bool = False,
                 remembered: str | None = None) -> workflows.Filters:
    """The list's filters as the address gives them (`project_id`: a project page's own project,
    which the address does not choose; `may_choose_mine`: the viewer is an admin of the
    instance, the only ones offered mine=1; `remembered`: the size the browser keeps)."""
    sort = params.get("sort") or "updated"
    return workflows.Filters(q=params.get("q", ""), tag=params.get("tag", ""),
                             project_id=project_id if project_id is not None else number(params.get("project")),
                             sort=sort if sort in SORT_NAMES else "updated", page=number(params.get("page")) or 1,
                             mine=may_choose_mine and params.get("mine") == "1",
                             size=list_size(params, remembered))


def remember_size(request: Request, response: Response) -> Response:
    """The browser keeps a size the address chose (only one offered), for the next list without one."""
    size = number(request.query_params.get("per"))
    if size in LIST_SIZES:
        response.set_cookie(SIZE_COOKIE, str(size), max_age=SIZE_COOKIE_AGE, httponly=True, samesite="lax",
                            secure=cookie_secure(request), path="/")  # Secure as every cookie of Flowyard's
    return response


def list_address(path: str, filters: workflows.Filters, *, page: int = 1, with_project: bool = True) -> str:
    """The address of the list at `path` with these filters (the defaults left out) on `page`."""
    pairs = [("mine", "1")] if filters.mine else []
    pairs += [("q", filters.q)] if filters.q else []
    if with_project and filters.project_id is not None:
        pairs.append(("project", str(filters.project_id)))
    pairs += [("tag", filters.tag)] if filters.tag else []
    pairs += [("sort", filters.sort)] if filters.sort != "updated" else []
    pairs += [("per", str(filters.size))] if filters.size != DEFAULT_LIST_SIZE else []
    pairs += [("page", str(page))] if page > 1 else []
    return path + (f"?{urlencode(pairs)}" if pairs else "")


def with_choice(target: str, name: str, value: str, dialog: str = "") -> str:
    """`target` (a path on this site) with ?<name>=<value>#<dialog>: the dialog open with what that names, such as
    Members with its choice of New member."""
    parts = urlsplit(target)
    query = [(key, one) for key, one in parse_qsl(parts.query, keep_blank_values=True) if key != name]
    return urlunsplit(("", "", parts.path, urlencode([*query, (name, value)]), dialog))


def with_saved(target: str, code: str) -> str:
    """`target` with ?saved=<code>, the toast of the page it answers."""
    return with_choice(target, "saved", code)


# --- what a row says ------------------------------------------------------------------------------

def relative_time(moment: datetime, zone: tzinfo, now: datetime | None = None) -> str:
    """When something happened, as the lists say it: "just now", "5 min ago", "3 h ago", then by the days of the
    instance's time zone "yesterday", "4 days ago", and the date."""
    now = now or utcnow()
    seconds = (now - moment).total_seconds()
    if seconds < 60:
        return i18n.translate(JUST_NOW)
    if seconds < 3600:
        return i18n.translate_with(MINUTES_AGO, None, count=int(seconds // 60))
    if seconds < 86400:
        return i18n.translate_with(HOURS_AGO, None, count=int(seconds // 3600))
    day = moment.astimezone(zone).date()
    days = (now.astimezone(zone).date() - day).days
    if days <= 1:  # (a day of 25 hours has more than one a day ago)
        return i18n.translate(YESTERDAY)
    if days < 30:
        return i18n.translate_plural("{count} days ago", days)
    date = i18n.translate_with(DATE, None, year=day.year, month=day.month, day=day.day)
    return i18n.translate_with(ON_DATE, None, date=date)


def exact_time(moment: datetime | None, zone: tzinfo) -> str:
    """The date and the time in the instance's time zone ("2026-12-25 13:05"); "" for none."""
    return f"{moment.astimezone(zone):%Y-%m-%d %H:%M}" if moment else ""


def changed_text(moment: datetime, who: User | None, zone: tzinfo) -> str:
    """"Updated 2 h ago, Olivia"; without the name when the account is gone."""
    when = relative_time(moment, zone)
    return i18n.translate_with(UPDATED_BY, None, when=when, name=who.name) if who else \
        i18n.translate_with(UPDATED, None, when=when)


def row(workflow: Workflow, viewer: User, zone: tzinfo, *, may_copy: bool, may_manage: bool,
        project_visible: bool = True, save_again: bool = False) -> dict[str, Any]:
    """One workflow as its row shows it; its menu opens it, duplicates it when the viewer is an
    editor of its project (may_copy) and moves and deletes it when they own it (may_manage; design
    of roles and workflow permissions, W2); project_visible: its project is a link (somebody
    granted the workflow alone reads its name only, W3)."""
    return {"id": workflow.id, "name": workflow.name, "href": f"/workflows/{workflow.id}", "may_copy": may_copy,
            "may_manage": may_manage, "project_visible": project_visible,
            "project_id": workflow.project_id, "project": projects.label(workflow.project, viewer),
            "color": workflow.project.color, "tags": [tag.name for tag in workflow.tags],
            "updated": changed_text(workflow.updated_at, workflow.updated_by_user, zone),
            "uat": workflow.uat_version.number if workflow.uat_version else None,
            "production": workflow.production_version.number if workflow.production_version else None,
            "uat_on": workflow.uat_active, "production_on": workflow.production_active,
            "save_again": save_again}  # a version's author is gone (plan 82: authors.py)


# --- the list and its page ------------------------------------------------------------------------

def tag_select(db: Session, viewer: User, filters: workflows.Filters, *,
               drop_unoffered: bool = False) -> tuple[workflows.Filters, dict[str, Any]]:
    """(the filters, the tag select): the tags of the workflows in view by their folded names, and
    the one chosen, whose folded name is the address's tag's, as the list filters (?tag=CREME
    chooses "Crème"). A tag in the address that is not offered stays in the select, so it shows
    what the list is filtered by (a link to a tag no workflow has any more); after a change of the
    project in place (drop_unoffered) such a tag is dropped instead, from the filters too: the
    select says "All tags", and the list and its address are without it."""
    offered = workflows.visible_tags(db, viewer, project_id=filters.project_id, mine=filters.mine)
    wanted = fold(filters.tag)
    chosen = next((tag for tag in offered if fold(tag) == wanted), None) if wanted else None
    if wanted and chosen is None:
        if drop_unoffered:
            return dataclasses.replace(filters, tag=""), {"options": offered, "selected": ""}
        offered.insert(0, filters.tag)
        chosen = filters.tag
    return filters, {"options": offered, "selected": chosen or ""}


def list_context(db: Session, viewer: User, filters: workflows.Filters, *, path: str,
                 in_project: bool, project_changed: bool = False, may_create: bool = True) -> dict[str, Any]:
    """What templates/_workflow_list.html shows: the rows of one page, each with what its menu
    may do, what kind of empty state (nothing matches the filters, an empty project, nothing at
    all), the pages around it, the address of the list as shown (`here`, where its forms come back
    to) and the tag select (tag_select; overview.js takes its options from the list redrawn in place).
    project_changed: overview.js redraws the list after a change of the project (?changed=project).
    may_create: the empty state offers "New workflow" (a project's page: an editor of it)."""
    filters, tags = tag_select(db, viewer, filters, drop_unoffered=project_changed)
    found = workflows.list_visible(db, viewer, filters)
    held = roles.effective_roles(db, viewer, {workflow.project_id: workflow.project
                                              for workflow in found.items}.values())
    on_workflow = roles.workflow_roles(db, viewer, found.items)
    keeps_project = not in_project
    filtered = bool(filters.q.strip() or filters.tag.strip() or filters.mine
                    or (keeps_project and filters.project_id is not None))
    clear = workflows.Filters(sort=filters.sort, project_id=filters.project_id if in_project else None,
                              size=filters.size)  # clearing the filters keeps the size of the pages
    asking, zone = authors.needing(db, found.items), instance_settings.time_zone(db)
    return {
        "rows": [row(workflow, viewer, zone, may_copy=roles.at_least(held[workflow.project_id], "editor"),
                     may_manage=roles.at_least(on_workflow[workflow.id], "owner"),
                     project_visible=held[workflow.project_id] is not None,
                     save_again=workflow.id in asking) for workflow in found.items],
        "found": found, "in_project": in_project, "may_create": may_create,
        "empty": "filtered" if filtered else "project" if in_project else "nothing",
        "clear_address": list_address(path, clear, with_project=keeps_project),
        "previous_address": list_address(path, filters, page=found.page - 1, with_project=keeps_project)
        if found.page > 1 else None,
        "next_address": list_address(path, filters, page=found.page + 1, with_project=keeps_project)
        if found.page < found.pages else None,
        "here": list_address(path, filters, page=found.page, with_project=keeps_project), "tags": tags,
        # the choice of the size at the bottom (plan 50); none when the list fits the smallest page
        "size": {"sizes": LIST_SIZES, "chosen": filters.size}
        if found.total > LIST_SIZES[0] else None,
    }


def editable(db: Session, viewer: User, found: list[Project]) -> list[Project]:
    """Those of the projects where the viewer is at least an editor (a workflow can go there)."""
    held = roles.effective_roles(db, viewer, found)
    return [project for project in found if roles.at_least(held[project.id], "editor")]


def project_choices(db: Session, viewer: User, also: Project | None = None) -> list[Project]:
    """The projects a workflow can go to: those of the viewer's lists, and `also` (the project of
    the page or of the workflow, an admin's look into another's personal project) when it is not
    among them; of these only the ones where the viewer is at least an editor."""
    return editable(db, viewer, with_project(projects.visible_projects(db, viewer), also))


def with_project(choices: list[Project], also: Project | None) -> list[Project]:
    """`choices` and, at their end, `also` when it is not among them."""
    if also is None or any(project.id == also.id for project in choices):
        return choices
    return [*choices, also]


def project_options(choices: list[Project], viewer: User) -> list[tuple[str, str]]:
    """(id, name as the viewer calls it) of each project, for a select."""
    return [(str(project.id), projects.label(project, viewer)) for project in choices]


def new_workflow_form(viewer: User, choices: list[Project], *, preselected: Project | None,
                      typed: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The form "New workflow": its projects (the page's own preselected, else the personal one)
    and, after a refusal, what was typed. An account without its personal project yet (created
    before projects existed, by hand) chooses it as "" (workflows.create then creates it)."""
    typed = typed or {}
    personal = next((project for project in choices
                     if project.kind == "personal" and project.owner_user_id == viewer.id), None)
    options = project_options(choices, viewer)
    if personal is None:
        options.insert(0, ("", i18n.translate(projects.PERSONAL)))
    default = preselected or personal
    chosen = typed["project_id"] if "project_id" in typed else str(default.id) if default else ""
    return {"name": typed.get("name", ""), "selected": chosen, "options": options}


def overview_page(request: Request, db: Session, viewer: User, filters: workflows.Filters, *,
                  problems: list[Problem] | None = None, typed: Mapping[str, str] | None = None,
                  status_code: int = 200, open_form: str = "new") -> Response:
    """The overview; after a refused "New workflow" (problems) with its form open and what was typed."""
    listing = list_context(db, viewer, filters, path="/", in_project=False)
    filtered_by = projects.get_visible(db, viewer, filters.project_id) if filters.project_id is not None else None
    # The project filter: the viewer's projects, and the one the list is filtered by (an admin's
    # look into another's personal project), where its rows are. New workflow and the dialog Move
    # to project: those of them where the viewer is at least an editor.
    listed = projects.visible_projects(db, viewer)
    shown = with_project(listed, filtered_by)
    targets = editable(db, viewer, shown)
    in_lists = {project.id for project in listed}
    return render(request, "overview.html", {
        "section": "overview", "filters": filters, "listing": listing, "here": listing["here"],
        "sort_names": SORT_NAMES, "tags": listing["tags"], "may_choose_mine": projects.is_admin(viewer),
        "filter_projects": project_options(shown, viewer), "move_options": project_options(targets, viewer),
        "new": new_workflow_form(viewer, [project for project in targets if project.id in in_lists],
                                 preselected=None, typed=typed),
        "problems": problems or [], "open_form": open_form if problems else None,
    }, status_code)


def list_fragment(request: Request, listing: dict[str, Any]) -> Response:
    """The list alone (?fragment=list), for overview.js, which redraws it in place."""
    return render(request, LIST_TEMPLATE, {"listing": listing})


@router.get("/")
def overview(request: Request, fragment: str = "", db: Session = DB) -> Response:
    if through_key(request):  # a key is no session: 403, as on every other page
        raise KeyRefused(SESSION_REQUIRED)
    viewer = request.state.viewer
    user = db.get(User, viewer["id"]) if viewer else None
    if user is None:
        return RedirectResponse("/setup" if accounts.needs_setup(db) else "/login", status_code=303)
    filters = filters_from(request.query_params, may_choose_mine=projects.is_admin(user),
                           remembered=request.cookies.get(SIZE_COOKIE))
    if fragment == "list":
        return remember_size(request, list_fragment(request, list_context(
            db, user, filters, path="/", in_project=False,
            project_changed=request.query_params.get("changed") == "project")))
    return remember_size(request, overview_page(request, db, user, filters))
