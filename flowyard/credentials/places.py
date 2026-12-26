# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a credential keeps its values, as an admin decides it (the owner, 7. 12.): the place a person's credential
goes when the admin turned the choice off (instance_settings.credential_store_default / _locked), and an admin's
move of a credential to another place from the list of credentials. The move itself is service.update's."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from .. import audit, instance_settings, projects, roles
from ..i18n_keys import N_
from ..models import CREDENTIAL_ENVIRONMENTS, User
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBox
from ..secrets import placing

MOVE_REFERENCED = N_("It takes a secret its vault already had: choose it again in another place, in its form.")


def chooses(db: Session, actor: User) -> bool:
    """Whether the person chooses the place of a credential: an admin of the instance always, others unless an admin
    turned the choice off."""
    return projects.is_admin(actor) or not instance_settings.credential_store_locked(db)


def placed(db: Session, actor: User, store_id: Any) -> Any:
    """The place a person's credential goes: with the choice turned off by an admin, the admin's place whatever the
    form says; an admin of the instance still chooses."""
    return store_id if chooses(db, actor) else instance_settings.credential_store_default(db)


def target(db: Session, actor: User, credential_id: Any, store_id: Any, by_admin: bool) -> tuple[Any, Any]:
    """The credential an update changes (one the actor manages, or any an admin sees for a move) and the place it
    goes: service.KEEP when the choice is the admin's and the person asked for another."""
    from . import service

    credential = service.get_visible(db, actor, credential_id) if by_admin else service.managed(db, actor, credential_id)
    if store_id is not service.KEEP and not by_admin and not chooses(db, actor):
        store_id = service.KEEP  # the choice is the admin's: it stays where it is, even if it asks for the default
        # (security review of 7. 12.: an edit asking for the default undid an admin's move)
    return credential, store_id


def move(db: Session, actor: User, box: SecretBox, credential_id: Any, store_id: int | None,
         ip: str | None = None) -> Any:
    """An admin of the instance moves a credential's values to another place (from the list of credentials), as an
    edit's move: Flowyard's own secrets go there and leave the old place. One that references a secret its vault
    already had is refused: that secret is not Flowyard's to carry."""
    from . import service

    if not projects.is_admin(actor):
        raise roles.Forbidden(service.MAY_NOT_MANAGE)
    credential = service.get_visible(db, actor, credential_id)
    if credential.store_id == store_id:
        return credential  # where it is already: nothing to refuse either (review of 7. 12.)
    if any(placing.foreign(credential.refs, environment) for environment in CREDENTIAL_ENVIRONMENTS):
        raise Invalid([FieldProblem("store", MOVE_REFERENCED)])
    before = service.store_name(db, credential)
    try:
        moved = service.update(db, actor, box, credential.id, store_id=store_id, ip=ip, by_admin=True)
    except Invalid as refused:  # a move has no fields for the values: what its vault says, not what each lacks
        raise Invalid([one for one in refused.problems if one.field == "store"] or refused.problems) from None
    audit.record(db, "credential.moved", actor=actor, target_type="credential", target_id=moved.id,
                 details={"from": before or "Flowyard", "to": service.store_name(db, moved) or "Flowyard"}, ip=ip)
    return moved
