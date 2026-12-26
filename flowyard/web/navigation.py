# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope (same author).
"""The main menu as data: one list, from which base.html draws the side panel and, on a phone,
the menu under the top row.

The menu shows only pages that exist and that the user may open; nothing greyed out, nothing
"coming soon". Whom an item is shown must match the rule of its route (tests/test_navigation.py opens
every item as every role).

Under the overview the panel lists the projects of the user's lists (projects.visible_projects:
the personal project first, then the team projects by name), each with its colour and its number
of workflows; at most PANEL_PROJECTS of them, then "New project" (every member makes team
projects) and "All projects" (/projects). The panel also knows
the address of the style sheet of the colours of every project the user sees (web/project_colors.py),
which base.html links."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from markupsafe import Markup
from starlette.requests import Request

from .. import projects, release_notes, updates
from ..custom_steps import rights
from ..i18n_keys import N_
from ..models import ADMIN_ROLES, User
from . import project_colors

log = logging.getLogger("flowyard.web")


@dataclass(frozen=True)
class Item:
    """One entry of the menu. `key` is the `section` a page passes to render() to be marked as
    the current page; `label` is a translation key; `icon` a name of templates/_icons.html."""

    key: str
    label: str
    href: str
    icon: str
    allowed: Callable[[str | None], bool] | None = None  # by the instance role; None: everyone signed in


MENU: tuple[Item, ...] = (
    Item("overview", N_("Overview"), "/", "overview"),
    Item("insights", N_("Insights"), "/insights", "chart"),
    Item("credentials", N_("Credentials"), "/credentials", "key"),  # plan 21
    Item("groups", N_("Groups"), "/groups", "users"),  # one's groups; a group admin adds people (plan 28d)
    # a section of its own (plan 60); who sees it is custom_steps.rights' (review of plan 60, M6)
    Item("custom-steps", N_("Custom steps"), "/custom-steps", "puzzle", lambda role: rights.may_make_role(role)),
    Item("settings", N_("Settings"), "/settings", "settings", lambda role: role in ADMIN_ROLES),
)
# The projects of the panel come after this item.
PROJECTS_AFTER = "overview"
PANEL_PROJECTS = 12
WHY_KEPT = 300.0  # seconds: whether Flowyard could update itself changes only by hand
ALL_PROJECTS_HREF = "/projects"
NEW_PROJECT_HREF = "/projects#new"

# My account is not in the menu: the account button at the foot of the panel opens it.
ACCOUNT_HREF = "/account"

# What the pages call each instance role.
ROLE_NAMES = {"admin": N_("Admin"), "member": N_("Member")}


@dataclass(frozen=True)
class PanelProject:
    """A project in the side panel: what the viewer calls it, its colour and its workflows."""

    id: int
    label: str
    color: str
    count: int

    @property
    def href(self) -> str:
        return f"/projects/{self.id}"


@dataclass(frozen=True)
class NoticeRelease:
    version: str
    url: str
    published: str  # the date, e.g. 2026-11-27 ("" when GitHub gave none)
    notes: Markup  # the release notes as safe HTML (flowyard.release_notes)


@dataclass(frozen=True)
class UpdateNotice:
    """A release newer than the running version (the last check found it): the button at the
    foot of the side panel and its window with the notes of every skipped release, with the button
    that updates or the reason why it cannot (`reason`, a translation key)."""

    running: str
    latest: str
    latest_url: str
    releases: list[NoticeRelease]
    more_version: str
    reason: str | None


@dataclass(frozen=True)
class Panel:
    """The projects part of the side panel, and a new release when there is one."""

    projects: list[PanelProject]
    colors_href: str  # the style sheet of the colours of the projects the user sees
    update: UpdateNotice | None = None


def menu_for(viewer: dict[str, Any] | None) -> list[Item]:
    """The items the signed-in `viewer` (request.state.viewer) may open; none before sign-in."""
    if not viewer:
        return []
    return [item for item in MENU if item.allowed is None or item.allowed(viewer.get("instance_role"))]


def side_panel(request: Request) -> Panel | None:
    """The projects of the side panel for the signed-in user of `request` (labels in the request's
    language), read in the request's own session while it is open: a page that held one connection of the
    pool and waited for another stopped the whole instance (audit of 24. 12.); an error page opens one. None
    when they cannot be read: a page must still come without them."""
    own = getattr(request.state, "db", None)
    try:
        with nullcontext(own) if own is not None else request.app.state.database.session() as db:
            user = db.get(User, request.state.viewer["id"])
            if user is None:
                return None
            counts = projects.counts(db, user)
            shown = projects.visible_projects(db, user)[:PANEL_PROJECTS]
            return Panel([PanelProject(project.id, projects.label(project, user), project.color,
                                       counts.get(project.id, 0)) for project in shown],
                         colors_href=project_colors.href(projects.visible_colors(db, user)),
                         update=update_notice(request, db, user))
    except Exception:  # noqa: BLE001 - the page comes without the projects rather than not at all
        log.warning("cannot list the projects of the side panel", exc_info=True)
        return None


def update_notice(request: Request, db: Any, user: User) -> UpdateNotice | None:
    """The new release for the side panel, or None (nothing newer; members and the like see no
    notice: only admins look after the instance, and every admin may run it)."""
    if not projects.is_admin(user):
        return None
    state = updates.state(db)
    if not state.is_newer or state.latest is None:
        return None
    releases = [NoticeRelease(release.version, release.url, release.published_at[:10],
                              Markup(release_notes.to_html(release.body, state.repository)))
                for release in state.releases]
    return UpdateNotice(state.running, state.latest, state.latest_url or "", releases, state.more_version,
                        _why_no_update(request))


def _why_no_update(request: Request) -> str | None:
    """updates.why_no_update, asked once in WHY_KEPT: six processes of git for each page of an admin otherwise."""
    state, now = request.app.state, time.monotonic()
    if state.no_update is None or now - state.no_update[0] > WHY_KEPT:
        state.no_update = now, updates.why_no_update(state.settings)
    return state.no_update[1]


def initials(name: str | None) -> str:
    """The letters in the account circle: the first letter of at most two words, in capitals
    ("Olivia Owner" -> "OO"); "?" for an empty name."""
    return "".join(word[0] for word in (name or "").split()[:2]).upper() or "?"


def page_address(section: str | None) -> str:
    """The address of the page of `section` (the key a page passes to render()): its menu item's,
    /account for My account, the start page for anything else."""
    if section == "account":
        return ACCOUNT_HREF
    return next((item.href for item in MENU if item.key == section), "/")


def return_path(request: Request, section: str | None = None, here: str | None = None) -> str:
    """Where the quick theme switch comes back to (its `next`): the page as it was asked for,
    path and query, but without ?saved=, so the toast of the last save does not come again. A
    page that a POST drew (a refused form) cannot be asked for again, its address only takes
    POST: the switch then goes to `here`, the address of what the page shows (a project page
    passes its own), else to the page of its section."""
    if request.method not in ("GET", "HEAD"):
        return here or page_address(section)
    query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "saved"])
    return request.url.path + (f"?{query}" if query else "")
