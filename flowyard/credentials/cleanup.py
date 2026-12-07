# SPDX-License-Identifier: AGPL-3.0-or-later
"""What goes with a credential when it, its workflow or its project goes, or when its workflow moves (spec
2026-11-29-flowyard-secret-stores-design.md; plan 24 and its review): Flowyard's own secrets in a vault deleted
(audited by name; a vault that fails stops a deletion by hand, and is said in the audit when the trash empties),
a one workflow's credential moving with its workflow."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..models import Credential, SecretStore, User
from ..models.credentials import MAX_CREDENTIAL_NAME
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBox
from ..secrets import placing
from ..secrets.base import StoreFailed
from ..text_keys import fold
from .service import box_of


def vacate(db: Session, actor: User | None, box: SecretBox, credential: Credential, ip: str | None, *,
            strict: bool) -> None:
    """The credential's own secrets deleted from its vault (audited by name); a vault that fails: Invalid when
    strict, else said in the audit (credential.left_in_vault)."""
    connection = db.get(SecretStore, credential.store_id) if credential.store_id else None
    if connection is None:
        return
    try:
        gone = placing.remove_own(box, connection, placing.mark_of(credential), ["production", "uat"])
    except StoreFailed as failed:
        if strict:
            raise Invalid([FieldProblem("store", failed.message, failed.values)]) from None
        audit.record(db, "credential.left_in_vault", actor=actor, actor_email=None if actor else "trash",
                     target_type="credential", target_id=credential.id,
                     details={"store": connection.name, "why": failed.message}, ip=ip)
        return
    audit.record(db, "credential.vault_secrets_deleted", actor=actor, actor_email=None if actor else "trash",
                 target_type="credential", target_id=credential.id, details={"store": connection.name, "names": gone},
                 ip=ip)


def forget(db: Session, actor: User | None, credential: Credential, ip: str | None) -> None:
    audit.record(db, "credential.deleted", actor=actor, actor_email=None if actor else "trash",
                 target_type="credential", target_id=credential.id, details={"name": credential.name}, ip=ip)
    db.delete(credential)
    db.flush()


def forget_of_workflow(db: Session, actor: User | None, workflow_id: int, ip: str | None = None,
                       box: SecretBox | None = None) -> None:
    """The credentials of one workflow, deleted with it when it leaves the trash for good (plan 24: never
    widened to the whole project), and their own secrets in a vault (one that fails: said in the audit)."""
    for credential in db.scalars(select(Credential).where(Credential.workflow_id == workflow_id).order_by(Credential.id)):
        vacate(db, actor, box or box_of(db), credential, ip, strict=False)
        forget(db, actor, credential, ip)


def forget_of_project(db: Session, actor: User | None, project_id: int, ip: str | None = None,
                      box: SecretBox | None = None) -> None:
    """The credentials of a project that leaves the trash for good, and their own secrets in a vault (review of
    plan 24, I4: the database's cascade left them in the vault, unsaid)."""
    for credential in db.scalars(select(Credential).where(Credential.project_id == project_id).order_by(Credential.id)):
        vacate(db, actor, box or box_of(db), credential, ip, strict=False)
        forget(db, actor, credential, ip)


def move_with_workflow(db: Session, actor: User, workflow_id: int, project_id: int, ip: str | None = None) -> None:
    """The credentials of one workflow go with it to another project (review of plan 24, I6): a name the project
    has already gets a number; their own secrets keep carrying the workflow's key."""
    for credential in db.scalars(select(Credential).where(Credential.workflow_id == workflow_id).order_by(Credential.id)):
        name, number = credential.name, 2
        while db.scalar(select(Credential.id).where(Credential.project_id == project_id,
                                                    Credential.name_key == fold(name), Credential.id != credential.id)):
            name, number = f"{credential.name} ({number})"[:MAX_CREDENTIAL_NAME], number + 1
        before = credential.project_id
        credential.project_id, credential.name, credential.name_key = project_id, name, fold(name)
        db.flush()
        audit.record(db, "credential.moved", actor=actor, target_type="credential", target_id=credential.id,
                     details={"from": before, "to": project_id, "name": name, "workflow": workflow_id}, ip=ip)
