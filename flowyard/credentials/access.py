# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who reads, uses and manages a credential (spec 2026-11-29-flowyard-credentials-design.md; the 0.1
design's rules on today's projects), and the hosts its values may go to.

- read (it in lists, never its values): a member of its project in any role, an admin of the
  instance, one it is shared with; a service key with a reading scope, of a team project;
- use (choose it in a step, run with it): an editor and up of its project by their own membership,
  or one it is shared with (user or owner). An admin's override of projects does not count: an admin
  uses another's credential only with a grant, which they may give themselves (an audited event);
- manage (values, hosts, the UAT exception, sharing, delete): an owner of its project (an admin of the
  instance too), or one it is shared with as owner."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import and_, exists, not_, or_, select, true
from sqlalchemy.orm import Session

from .. import authors, projects, roles
from ..models import Credential, CredentialMember, GroupMember, Project, ProjectMember, User
from ..net.hosts import ascii_host
from ..principals import ServiceKeyViewer, Viewer, key_limit_of

HOST = re.compile(r"(\*\.)?[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")
MAX_HOSTS = 100
CREDENTIAL_READING_SCOPES = frozenset({"*", "credentials:read"})


def _grants(user_id: int) -> Any:
    """The grant rows of the user: their own and their groups'."""
    groups = select(GroupMember.group_id).where(GroupMember.user_id == user_id)
    return or_(CredentialMember.user_id == user_id, CredentialMember.group_id.in_(groups))


def granted(db: Session, viewer: Viewer, credential: Credential) -> str | None:
    """The highest grant of the credential to the viewer: "owner", "user" or None."""
    if not isinstance(viewer, User):
        return None
    rows = db.execute(select(CredentialMember.role, CredentialMember.user_id, CredentialMember.added_by)
                      .where(CredentialMember.credential_id == credential.id, _grants(viewer.id)))
    found = {role for role, user_id, added_by in rows if not lapsed(db, credential, user_id, added_by, viewer.id)}
    if "owner" in found:
        return "owner"
    return "user" if "user" in found else None


def lapsed(db: Session, credential: Credential, user_id: int | None, added_by: int | None,
           through_group: int | None = None) -> bool:
    """Whether a grant no longer counts (audit of 5. 12., access I2): the one its maker got by making it (nobody
    else gave it), once the maker is no editor of the credential's project: taken out of it, made a viewer, out of
    the group that gave the role. A grant somebody else gave stays, as any sharing. A grant the maker gave a group
    counts for the others of the group; for the maker (`through_group`: who asks through it) it lapses the same way
    (security audit of 12. 12.: shared with a group of their own, the maker kept everything after leaving)."""
    holder = user_id if user_id is not None else through_group
    if holder is None or holder != credential.created_by or added_by != holder:
        return False
    maker, project = db.get(User, holder), db.get(Project, credential.project_id)
    return maker is None or project is None or not roles.at_least(roles.effective_role(db, maker, project), "editor")


def _lapsed_condition(viewer: User) -> Any:
    """lapsed() of a grant of the viewer's (their own, or a group's they gave), as a condition on CredentialMember
    and Credential."""
    if projects.is_admin(viewer):
        return ~true()
    editor = or_(exists().where(Project.id == Credential.project_id, Project.kind != "team",
                                Project.owner_user_id == viewer.id),
                 exists().where(ProjectMember.project_id == Credential.project_id, roles.memberships_of(viewer.id),
                                ProjectMember.role.in_(("editor", "owner"))))
    # IS NOT NULL first: a giver or a maker since deleted (NULL) is not the viewer, and must give false here, not
    # the unknown that would hide the row (review of the audit, 6)
    # the viewer's own grant, or a group's that the viewer gave (the rows asked are the viewer's and their groups')
    return and_(or_(CredentialMember.user_id == viewer.id, CredentialMember.user_id.is_(None)),
                CredentialMember.added_by.is_not(None),
                CredentialMember.added_by == viewer.id, Credential.created_by.is_not(None),
                Credential.created_by == viewer.id, not_(editor))


def _in_selection(viewer: Viewer, credential: Credential) -> bool:
    """A key limited to workflows reads those workflows' credentials, and all of the projects it chose (audit of
    5. 12., access M2: not every credential of a chosen workflow's project)."""
    limit = key_limit_of(viewer)
    return limit is None or not limit.workflows or credential.project_id in limit.projects \
        or credential.workflow_id in limit.workflows


def _selection_condition(viewer: Viewer) -> Any:
    limit = key_limit_of(viewer)
    if limit is None or not limit.workflows:
        return true()
    return or_(Credential.project_id.in_(sorted(limit.projects)), Credential.workflow_id.in_(sorted(limit.workflows)))


def may_take_secrets(db: Session, user: User, project: Project) -> bool:
    """Whether the user may list and reference a vault's secrets of the project (plan 24): an editor and up by
    their own membership; an admin's override does not count, as for using a credential (review of plan 24)."""
    return isinstance(user, User) and roles.at_least(roles.own_role(db, user, project), "editor")


def may_read(db: Session, viewer: Viewer, credential: Credential) -> bool:
    """Whether the viewer reads it; a key limited to a selection only within it (projects.get_visible)."""
    if isinstance(viewer, ServiceKeyViewer):  # the names of team projects' credentials, with the scope alone
        return db.scalar(select(Credential.id).where(Credential.id == credential.id, visible_condition(viewer))) is not None
    try:
        projects.get_visible(db, viewer, credential.project_id)
    except projects.NotFound:
        return key_limit_of(viewer) is None and granted(db, viewer, credential) is not None
    return _in_selection(viewer, credential)


def may_use(db: Session, viewer: Viewer, credential: Credential) -> bool:
    if not isinstance(viewer, User) or viewer.disabled:
        return False
    if granted(db, viewer, credential) is not None:
        return True
    return roles.at_least(roles.own_role(db, viewer, db.get(Project, credential.project_id)), "editor")


def run_may_use(db: Session, person: Any, credential: Credential) -> bool:
    """Whether a run acting for `person` uses the credential (plan 82: authors.py). An account as may_use says, also
    one turned off since it saved the version: the run goes on as it was set up. A Standing (the project, in the role
    a deleted author had there): the credentials of that project, as an editor of it; nothing shared from elsewhere."""
    if isinstance(person, authors.Standing):
        return credential.project_id == person.project_id and roles.at_least(person.role, "editor")
    if not isinstance(person, User):
        return False
    if granted(db, person, credential) is not None:
        return True
    return roles.at_least(roles.own_role(db, person, db.get(Project, credential.project_id)), "editor")


def may_manage(db: Session, viewer: Viewer, credential: Credential) -> bool:
    if not isinstance(viewer, User) or viewer.disabled:
        return False
    if granted(db, viewer, credential) == "owner":
        return True
    return roles.effective_role(db, viewer, db.get(Project, credential.project_id)) == "owner"


def visible_condition(viewer: Viewer) -> Any:
    """The credentials the viewer reads, as a condition on Credential."""
    project_seen = exists().where(Project.id == Credential.project_id,
                                  projects.visible_condition(viewer, include_others_personal=True))
    if isinstance(viewer, ServiceKeyViewer):
        if viewer.scopes.isdisjoint(CREDENTIAL_READING_SCOPES):
            return Credential.id.is_(None)
        return and_(exists().where(Project.id == Credential.project_id, Project.kind == "team",
                                   Project.deleted_at.is_(None), projects.selection_condition(viewer)),
                    _selection_condition(viewer))  # within a limited key's selection
    if key_limit_of(viewer) is not None:  # a key limited to a selection: nothing shared outside it
        return and_(project_seen, _selection_condition(viewer))
    shared = exists().where(CredentialMember.credential_id == Credential.id, _grants(viewer.id),
                            not_(_lapsed_condition(viewer)))
    return or_(project_seen, and_(shared, exists().where(Project.id == Credential.project_id,
                                                          Project.deleted_at.is_(None))))


def parse_hosts(text: str) -> list[str]:
    """The hosts of a field, one a line: a name or *.name, lower case and ASCII (IDNA); ValueError for
    anything else (a scheme, a path, a port)."""
    found: list[str] = []
    for line in (text or "").splitlines():
        line = line.strip().rstrip(".").lower()
        if not line:
            continue
        wild = line.startswith("*.")
        name = ascii_host(line[2:] if wild else line)
        if name is None:
            raise ValueError(line)
        host = f"*.{name}" if wild else name
        if not HOST.fullmatch(host) or len(host) > 253:
            raise ValueError(line)
        if host not in found:
            found.append(host)
    if len(found) > MAX_HOSTS:
        raise ValueError("too many")
    return found


def host_allowed(host: str, allowed: list[str]) -> bool:
    """Whether a request's host is one of `allowed` (a name, or *.name for the names under it)."""
    host = ascii_host(host or "") or ""
    if not host:
        return False
    return any(host.endswith(pattern[1:]) and host != pattern[2:] if pattern.startswith("*.") else host == pattern
               for pattern in allowed)
