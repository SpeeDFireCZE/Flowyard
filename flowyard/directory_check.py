# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accounts gone from LDAP (plan 47; the owner chose it on 4. 12.: the directory checked daily, SSO left to the
admins, as a provider has no list of people). Settings → Tasks → Accounts gone from LDAP, once an admin turns it on,
asks the directory, with its service account, for each active LDAP account by the directory's own number of the entry,
else by its DN (and the user filter with any name):

- one that was moved or renamed there keeps its account, under its new name, and so does one whose entry was made anew
  at its place; somebody else who has the place now is not them (external.is_theirs);
- one whose address the directory has in another entry (somebody moved before it told us their number, or whose entry was
  made anew at another place) is left to the admins, by name: nobody is matched by the e-mail alone (S12);
- one the directory no longer has, on whom nobody relies (_relied_on), is deleted;
- one with workflows of its own, a version it saved that runs, a team project it owns, or a credential it gave to
  others is disabled (its sessions end, its keys stop) and marked: Users shows "Not in the directory"; an admin decides
  what becomes of them, and once none is left it is deleted at the next check;
- a directory that cannot be asked, or one in which more than a few and a half of the accounts are gone at once (a
  base DN or a filter changed, a directory being moved), changes nothing: the task fails and says so."""
from __future__ import annotations

import dataclasses
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import authors, users_admin
from .auth import dn as dns
from .auth import external, ldap
from .credentials import access
from .i18n_keys import N_
from .models import DirectoryGone, Project, ProjectMember, User, Workflow, utcnow
from .task_jobs import JobFailed

LDAP_OFF = N_("Sign-in through LDAP is off: nothing to check.")
CHECKED = N_("{checked} accounts checked: {deleted} deleted and {disabled} disabled, gone from the directory.")
LEFT = N_("{checked} accounts checked: {deleted} deleted and {disabled} disabled, gone from the directory. Look at these "
          "yourself, the directory has their address in another entry: {left}.")
NOT_ASKED = N_("The directory could not be asked, nothing was changed: {detail}")
TOO_MANY = N_("{count} of {checked} accounts are missing from the directory at once: nothing was changed. Check the "
              "directory's settings (the base DN, the user filter).")
SAFE_COUNT = 3  # up to this many gone at once is never too many

log = logging.getLogger("flowyard.directory_check")


ACTOR = users_admin.SystemActor(email="the directory check")


@dataclasses.dataclass(frozen=True)
class Report:
    checked: int
    deleted: int
    disabled: int
    left: str = ""  # the names of those left to the admins


def _relied_on(db: Session, user: User) -> bool:
    """Whether deleting the account would take something others rely on: workflows of its own, a version it saved
    that runs in production or UAT (its runs act as the one who saved it), a team project it owns (review of the
    night, I3), a credential of its personal project that others were given (audit of 24. 12.: it went to the trash
    with the project, and a month later their runs failed)."""
    own = select(func.count(Workflow.id)).join(Project, Project.id == Workflow.project_id).where(
        Project.kind == "personal", Project.owner_user_id == user.id, Workflow.deleted_at.is_(None))
    owned = select(func.count(ProjectMember.project_id)).join(Project, Project.id == ProjectMember.project_id).where(
        ProjectMember.user_id == user.id, ProjectMember.role == "owner", Project.kind == "team",
        Project.deleted_at.is_(None))
    return any(db.scalar(query) for query in (own, owned)) or authors.running_of(db, user.id) > 0 \
        or bool(access.lent_by(db, user.id))


def run(db: Session, directory: Any) -> Report:
    """Check every active LDAP account; JobFailed (nothing changed) when the directory cannot be asked or too many
    are gone at once."""
    people = list(db.scalars(select(User).where(User.auth_source == "ldap", User.disabled.is_(False),
                                                User.external_id.is_not(None)).order_by(User.id)))
    marked = list(db.scalars(select(User).join(DirectoryGone, DirectoryGone.user_id == User.id)
                             .where(User.external_id.is_not(None))))
    whose = dict(db.execute(select(User.directory_number, User.id).where(User.directory_number.is_not(None))).all())
    db.commit()  # the connection goes back to the pool while the directory is asked
    try:  # every question first: a directory failing halfway changes nothing (review of the night, minor)
        asked = [*people, *marked]
        entries = directory.look_up([(one.external_id, one.directory_number) for one in asked])
        there = {one.id: entry for one, entry in zip(asked, entries, strict=True)
                 if entry is not None and whose.get(entry.number, one.id) == one.id and external.is_theirs(one, entry)}
        missing = [one for one in people if one.id not in there]
        elsewhere = directory.with_address([one.email for one in missing]) if missing else set()
    except ldap.Unavailable as error:
        raise JobFailed(NOT_ASKED, {"detail": str(error)[:300]}) from None
    gone = [one for one in missing if one.email not in elsewhere]
    if len(gone) > SAFE_COUNT and len(gone) * 2 > len(people) or (gone and len(gone) == len(people) > 1):
        raise JobFailed(TOO_MANY, {"count": len(gone), "checked": len(people)})
    for one in people:
        if one.id in there:
            external.keep_known(db, one, dns.normalize(there[one.id].dn), there[one.id].number, ip=None)
    deleted = disabled = 0
    for one in gone:
        if _relied_on(db, one):
            users_admin.disable(db, ACTOR, one.id)
            db.merge(DirectoryGone(user_id=one.id, found_at=utcnow()))
            disabled += 1
        else:
            users_admin.delete(db, ACTOR, one.id)
            deleted += 1
        db.flush()
    # one marked before on whom nobody relies any more: it goes now (the owner, 3. 12.)
    for one in marked:
        if one.id not in there and not _relied_on(db, one):
            users_admin.delete(db, ACTOR, one.id)
            deleted += 1
    left = [one for one in missing if one.email in elsewhere]
    for one in left:
        log.warning("account %s is no longer at its place in the directory, which has its e-mail address elsewhere", one.id)
    return Report(len(people), deleted, disabled, ", ".join(one.name for one in left[:10]) + (" …" if len(left) > 10 else ""))
