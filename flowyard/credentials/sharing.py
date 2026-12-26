# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whom a credential is shared with (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 2): a person or a group,
to use it without seeing it (user) or to manage it too (owner). As everywhere (R16), an account that is turned off is
there only for an admin of the instance: for anybody else the list leaves it out, and its number is nobody's."""
from __future__ import annotations

from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, membership, projects
from ..i18n_keys import N_
from ..models import CREDENTIAL_ROLES, Credential, CredentialMember, Group, User, utcnow
from ..db import removed
from ..projects import FieldProblem, Invalid, NotFound
from . import access, service

UNKNOWN_ROLE = N_("This role is unknown.")


def members(db: Session, viewer: Any, credential_id: Any) -> list[CredentialMember]:
    credential = service.get_visible(db, viewer, credential_id)
    query = select(CredentialMember).where(CredentialMember.credential_id == credential.id).order_by(CredentialMember.id)
    if not projects.is_admin(viewer):
        query = query.where(or_(CredentialMember.user_id.is_(None),
                                exists().where(User.id == CredentialMember.user_id, User.disabled.is_(False))))
    # without its maker's own grant once that counts no more (audit of 5. 12., access I2)
    return [row for row in db.scalars(query) if not access.lapsed(db, credential, row.user_id, row.added_by)]


def _given(db: Session, credential_id: int, user_id: int | None, group_id: int | None) -> CredentialMember | None:
    whom = CredentialMember.user_id == user_id if user_id is not None else CredentialMember.group_id == group_id
    return db.scalar(select(CredentialMember).where(CredentialMember.credential_id == credential_id, whom))


def share(db: Session, actor: User, credential_id: Any, *, user_id: int | None = None, group_id: int | None = None,
          role: str, ip: str | None = None) -> CredentialMember:
    """Share it with a user or a group (exactly one), or give who has it another role."""
    credential = service.managed(db, actor, credential_id)
    problems = [] if role in CREDENTIAL_ROLES else [FieldProblem("role", UNKNOWN_ROLE)]
    if (user_id is None) == (group_id is None):
        problems.append(FieldProblem("user_id", membership.CHOOSE_MEMBER))
    elif membership.name_of(db, actor, user_id=user_id, group_id=group_id) is None:
        problems.append(FieldProblem("user_id" if group_id is None else "group_id", membership.MEMBER_UNKNOWN))
    if problems:
        raise Invalid(problems)
    row = _given(db, credential.id, user_id, group_id)
    if row is None:
        row = CredentialMember(credential_id=credential.id, user_id=user_id, group_id=group_id, role=role,
                               added_by=actor.id, added_at=utcnow())
        try:
            with projects.not_found_if_gone(db, (Credential, credential.id)):
                db.add(row)
                db.flush()
        except IntegrityError:  # shared at the same moment, or the person or the group is gone
            row = _given(db, credential.id, user_id, group_id)
            if row is None:
                raise Invalid([FieldProblem("user_id" if group_id is None else "group_id", membership.MEMBER_UNKNOWN)]) \
                    from None
    elif user_id is not None and user_id != actor.id:
        row.added_by = actor.id  # given by somebody else now: no longer only its maker's own (access.lapsed)
    row.role = role
    db.flush()
    audit.record(db, "credential.shared", actor=actor, target_type="credential", target_id=credential.id,
                 details={"user": user_id, "group": group_id, "with": _with(db, user_id, group_id), "role": role,
                          "to_themselves": user_id == actor.id}, ip=ip)
    return row


def _with(db: Session, user_id: int | None, group_id: int | None) -> str:
    """The name of who a credential is shared with, for the audit."""
    one = db.get(User, user_id) if group_id is None else db.get(Group, group_id)
    return one.name if one is not None else ""


def unshare(db: Session, actor: User, credential_id: Any, member_id: Any, *, ip: str | None = None) -> None:
    credential = service.managed(db, actor, credential_id)
    row = projects.by_id(db, CredentialMember, member_id)
    if row is None or row.credential_id != credential.id or not removed(db, row):
        raise NotFound()
    audit.record(db, "credential.unshared", actor=actor, target_type="credential", target_id=credential.id,
                 details={"user": row.user_id, "group": row.group_id, "with": _with(db, row.user_id, row.group_id)}, ip=ip)
