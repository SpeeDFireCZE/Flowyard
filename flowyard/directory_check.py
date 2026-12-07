# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accounts gone from LDAP (plan 47; the owner chose it on 4. 12.: the directory checked daily, SSO left to the
admins, as a provider has no list of people). Settings → Tasks → Accounts gone from LDAP asks the directory, with
its service account, for each active LDAP account by its DN (and the user filter with any name):

- one the directory no longer has, without a workflow of its own (none in its personal project), is deleted;
- one with workflows of its own, a version it saved that runs, or a team project it owns is disabled (its sessions end, its keys stop) and marked: Users shows "Not in the
  directory"; an admin decides what becomes of its workflows, and once none is left it is deleted at the next check;
- a directory that cannot be asked, or one in which more than a few and a half of the accounts are gone at once (a
  base DN or a filter changed, a directory being moved), changes nothing: the task fails and says so."""
from __future__ import annotations

import dataclasses
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from . import users_admin
from .auth import ldap
from .i18n_keys import N_
from .models import DirectoryGone, Project, ProjectMember, User, Workflow, WorkflowVersion, utcnow
from .task_jobs import JobFailed

LDAP_OFF = N_("Sign-in through LDAP is off: nothing to check.")
CHECKED = N_("{checked} accounts checked: {deleted} deleted and {disabled} disabled, gone from the directory.")
NOT_ASKED = N_("The directory could not be asked, nothing was changed: {detail}")
TOO_MANY = N_("{count} of {checked} accounts are missing from the directory at once: nothing was changed. Check the "
              "directory's settings (the base DN, the user filter).")
SAFE_COUNT = 3  # up to this many gone at once is never too many


class _Check(users_admin.SystemActor):
    audit_email = "the directory check"


ACTOR = _Check()


@dataclasses.dataclass(frozen=True)
class Report:
    checked: int
    deleted: int
    disabled: int


def _has_workflows(db: Session, user: User) -> bool:
    """Whether deleting the account would take something others rely on: workflows of its own, a version it saved
    that runs in production or UAT (its runs act as the one who saved it), a team project it owns (review of the
    night, I3)."""
    own = select(func.count(Workflow.id)).join(Project, Project.id == Workflow.project_id).where(
        Project.kind == "personal", Project.owner_user_id == user.id, Workflow.deleted_at.is_(None))
    running = select(func.count(Workflow.id)).join(
        WorkflowVersion, or_(WorkflowVersion.id == Workflow.production_version_id,
                             WorkflowVersion.id == Workflow.uat_version_id)).where(
        WorkflowVersion.saved_by == user.id, Workflow.deleted_at.is_(None))
    owned = select(func.count(ProjectMember.project_id)).join(Project, Project.id == ProjectMember.project_id).where(
        ProjectMember.user_id == user.id, ProjectMember.role == "owner", Project.kind == "team",
        Project.deleted_at.is_(None))
    return any(db.scalar(query) for query in (own, running, owned))


def run(db: Session, directory: Any) -> Report:
    """Check every active LDAP account; JobFailed (nothing changed) when the directory cannot be asked or too many
    are gone at once."""
    people = list(db.scalars(select(User).where(User.auth_source == "ldap", User.disabled.is_(False),
                                                User.external_id.is_not(None)).order_by(User.id)))
    marked = list(db.scalars(select(User).join(DirectoryGone, DirectoryGone.user_id == User.id)))
    try:  # every question first: a directory failing halfway changes nothing (review of the night, minor)
        gone = [one for one in people if not directory.exists(one.external_id)]
        still_gone = [one for one in marked if not directory.exists(one.external_id or "")]
    except ldap.Unavailable as error:
        raise JobFailed(NOT_ASKED, {"detail": str(error)[:300]}) from None
    if len(gone) > SAFE_COUNT and len(gone) * 2 > len(people) or (gone and len(gone) == len(people) > 1):
        raise JobFailed(TOO_MANY, {"count": len(gone), "checked": len(people)})
    deleted = disabled = 0
    for one in gone:
        if _has_workflows(db, one):
            users_admin.disable(db, ACTOR, one.id)
            db.merge(DirectoryGone(user_id=one.id, found_at=utcnow()))
            disabled += 1
        else:
            users_admin.delete(db, ACTOR, one.id)
            deleted += 1
        db.flush()
    # one marked before whose workflows an admin has moved away since: it goes now (the owner, 3. 12.)
    for one in still_gone:
        if not _has_workflows(db, one):
            users_admin.delete(db, ACTOR, one.id)
            deleted += 1
    return Report(len(people), deleted, disabled)
