# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential that goes, by itself or with its workflow or project, and one that moves with its workflow (spec
2026-11-29-flowyard-secret-stores-design.md; plan 24 and its review). What it keeps in a vault is cleaned after the
commit that lets it go (keeping.left and clean)."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..db import removed
from ..models import Credential, User
from ..models.credentials import MAX_CREDENTIAL_NAME
from ..text_keys import fold


def forget(db: Session, actor: User | None, credential: Credential, ip: str | None) -> bool:
    """The credential deleted; False when somebody else deleted it meanwhile."""
    if not removed(db, credential):
        return False
    audit.record(db, "credential.deleted", actor=actor, actor_email=None if actor else "trash",
                 target_type="credential", target_id=credential.id, details={"name": credential.name}, ip=ip)
    return True


def of(db: Session, *, workflow_id: int | None = None, project_id: int | None = None) -> list[Credential]:
    """The credentials of one workflow, which go with it when it leaves the trash for good (plan 24: never widened to the
    whole project), or all of a project's."""
    whose = Credential.workflow_id == workflow_id if workflow_id is not None else Credential.project_id == project_id
    return list(db.scalars(select(Credential).where(whose).order_by(Credential.id)))


def move_with_workflow(db: Session, actor: User, workflow_id: int, project_id: int, ip: str | None = None) -> None:
    """The credentials of one workflow go with it to another project (review of plan 24, I6): a name the project
    has already gets a number; their own secrets keep carrying the workflow's key."""
    for credential in of(db, workflow_id=workflow_id):
        name, number = credential.name, 2
        while db.scalar(select(Credential.id).where(Credential.project_id == project_id,
                                                    Credential.name_key == fold(name), Credential.id != credential.id)):
            sign = f" ({number})"  # kept whole: cut off, a name of 100 characters was tried for ever (24. 12. 2026)
            name, number = credential.name[:MAX_CREDENTIAL_NAME - len(sign)] + sign, number + 1
        before = credential.project_id
        credential.project_id, credential.name, credential.name_key = project_id, name, fold(name)
        db.flush()
        audit.record(db, "credential.moved", actor=actor, target_type="credential", target_id=credential.id,
                     details={"from": before, "to": project_id, "name": name, "workflow": workflow_id}, ip=ip)
