# SPDX-License-Identifier: AGPL-3.0-or-later
# Adapted from Jellyscope (same author).
"""The main menu as data: one list, from which base.html draws the side panel and, on a phone,
the menu under the top row.

The menu shows only pages that exist and that the user may open; nothing greyed out, nothing
"coming soon". An item's roles must match the rule of its route (tests/test_navigation.py opens
every item as every role).

Under the overview the panel lists the projects of the user's lists (projects.visible_projects:
the personal project first, then the team projects by name), each with its colour and its number
of workflows; at most PANEL_PROJECTS of them, then "All projects" (/projects), and "New project"
for an admin of the instance, who alone creates team projects (R2). The panel also knows
the address of the style sheet of the colours of every project the user sees (web/project_colors.py),
which base.html links."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from starlette.requests import Request

from markupsafe import Markup

from .. import projects, release_notes, updates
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
    roles: tuple[str, ...] | None = None  # None: everyone signed in
    # or a rule of the instance role (custom_steps.rights.may_make_role): its section's rights in one place
    allowed: Any = None


def _rights() -> Any:
    from ..custom_steps import rights  # read at the call: a test may change it

    return rights


MENU: tuple[Item, ...] = (
    Item("overview", N_("Overview"), "/", "overview"),
    Item("insights", N_("Insights"), "/insights", "chart"),
    Item("credentials", N_("Credentials"), "/credentials", "key"),  # plan 21
    Item("groups", N_("Groups"), "/groups", "users"),  # one's groups; a group admin adds people (plan 28d)
    # a section of its own (plan 60); who sees it is custom_steps.rights' (review of plan 60, M6)
    Item("custom-steps", N_("Custom steps"), "/custom-steps", "puzzle", allowed=lambda role: _rights().may_make_role(role)),
    Item("settings", N_("Settings"), "/settings", "settings", ADMIN_ROLES),
)
# The projects of the panel come after this item.
PROJECTS_AFTER = "overview"
PANEL_PROJECTS = 12
ALL_PROJECTS_HREF = "/projects"
NEW_PROJECT_HREF = "/projects#new"

# My account is not in the menu: the account button at the foot of the panel opens it.
ACCOUNT_HREF = "/account"

# What the foot of the panel (and later My account) calls each instance role.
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
    foot of the side panel and its window with the notes of every skipped release. An owner gets
    the button that updates, or the reason why it cannot (`reason`, a translation key)."""

    running: str
    latest: str
    latest_url: str
    releases: list[NoticeRelease]
    more_version: str
    may_update: bool
    reason: str | None


@dataclass(frozen=True)
class Panel:
    """The projects part of the side panel, and a new release when there is one."""

    projects: list[PanelProject]
    may_create: bool  # "New project": every member of the instance (the owner, 3. 12.)
    colors_href: str  # the style sheet of the colours of the projects the user sees
    update: UpdateNotice | None = None


def menu_for(viewer: dict[str, Any] | None) -> list[Item]:
    """The items the signed-in `viewer` (request.state.viewer) may open; none before sign-in."""
    if not viewer:
        return []
    role = viewer.get("instance_role")
    return [item for item in MENU if (item.allowed(role) if item.allowed is not None
                                       else item.roles is None or role in item.roles)]


def side_panel(request: Request) -> Panel | None:
    """The projects of the side panel for the signed-in user of `request`, read in a session of
    their own (labels in the request's language); None before sign-in, and when they cannot be
    read: a page, an error page above all, must still come without them."""
    viewer = request.state.viewer if "state" in request.scope else None
    if not viewer:
        return None
    try:
        with request.app.state.database.session() as db:
            user = db.get(User, viewer["id"])
            if user is None:
                return None
            counts = projects.counts(db, user)
            shown = projects.visible_projects(db, user)[:PANEL_PROJECTS]
            return Panel([PanelProject(project.id, projects.label(project, user), project.color,
                                       counts.get(project.id, 0)) for project in shown],
                         may_create=True,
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
    reason = updates.why_no_update(request.app.state.settings)
    releases = [NoticeRelease(release.version, release.url, release.published_at[:10],
                              Markup(release_notes.to_html(release.body, state.repository)))
                for release in state.releases]
    return UpdateNotice(state.running, state.latest, state.latest_url or "", releases, state.more_version,
                        may_update=reason is None, reason=reason)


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
