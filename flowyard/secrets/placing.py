# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a credential's values go when it is kept in a vault (spec 2026-11-29-flowyard-secret-stores-design.md;
plan 24, Task 3), for credentials/service.py: values typed in the form become the credential's own secrets
(keyed for its project or its one workflow, marked as Flowyard's), a field may instead reference an existing
secret that carries the key of its project or workflow (a secret field only), and moving or deleting takes
care of Flowyard's own secrets only.

A referenced field is MARK in the values the service checks, so it counts as set. Flowyard's own secrets of a
credential carry the mark of its placing (refs["_mark"], made at random for each connection it is kept in), so two
connections to one vault, or two instances, never take each other's (review of plan 24, I2)."""
from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy.orm import Session

from ..credentials import access, store
from ..i18n_keys import N_
from ..models import Credential, Project, SecretStore, Workflow
from ..projects import FieldProblem
from ..secret_box import SecretBox
from . import connections, keys
from .base import MARK as MARK_FORM
from .base import StoreFailed

MARK = "\x00a secret of the vault"
NOT_ITS_SECRET = N_("That secret does not carry the key of this project or workflow.")
ONLY_SECRETS = N_("Only a secret value comes from a vault.")
NO_STORE = N_("A secret comes from a vault: choose where the values are kept.")
REFERABLE = ("token", "password", "value", "secret", "private_key")  # credentials.runtime.SECRET_FIELDS


def new_mark() -> str:
    return secrets.token_hex(6)


def mark_of(credential: Credential) -> str | None:
    """The mark of the credential's own secrets where it is kept now (None: none yet, or kept in Flowyard)."""
    found = str((credential.refs or {}).get("_mark") or "")
    return found if MARK_FORM.fullmatch(found) else None


def keys_for(db: Session, project_id: int, workflow_id: int | None) -> set[str]:
    """The key the credential's own secrets carry: its one workflow's, or its project's."""
    owner = db.get(Workflow, workflow_id) if workflow_id is not None else db.get(Project, project_id)
    return {keys.key_of(db, owner)}


def with_marks(given: dict[str, Any] | None, references: dict[str, str] | None) -> dict[str, Any]:
    """The typed values with MARK for each referenced field (so the checks count it as set)."""
    return {**(given or {}), **{field: MARK for field in (references or {})}}


def check_references(db: Session, box: SecretBox, connection: SecretStore, project_id: int, workflow_id: int | None,
                     references: dict[str, dict[str, str]], problems: list[FieldProblem], actor: Any = None) -> None:
    """Each reference a secret field's, of a secret the connection lists with the key of the project or of the
    credential's one workflow; chosen anew (`actor`), by an editor of the project by membership (an admin's
    override takes no secret)."""
    if actor is not None and not access.may_take_secrets(db, actor, db.get(Project, project_id)):
        for environment, chosen in references.items():
            problems += [FieldProblem(f"{environment}.{field}", NOT_ITS_SECRET) for field in chosen or {}]
        return
    allowed = {keys.key_of(db, db.get(Project, project_id))}
    if workflow_id is not None:
        allowed.add(keys.key_of(db, db.get(Workflow, workflow_id)))
    client = connections.client(box, connection)
    for environment, chosen in references.items():
        if not chosen:
            continue
        try:
            listed = {secret.ref: secret for secret in client.list(environment, wanted=allowed)}
        except StoreFailed as failed:
            problems.append(FieldProblem("store", failed.message, failed.values))
            return
        for field, ref in chosen.items():
            if field not in REFERABLE:
                problems.append(FieldProblem(f"{environment}.{field}", ONLY_SECRETS))
            elif not (listed.get(ref) and listed[ref].keys & allowed):
                problems.append(FieldProblem(f"{environment}.{field}", NOT_ITS_SECRET))


def current(box: SecretBox, credential: Credential, connection: SecretStore | None,
            environment: str) -> tuple[dict[str, str], dict[str, str]]:
    """(the values Flowyard keeps for it: in Flowyard, or its own secrets read from the vault; the refs of the
    secrets it only references). StoreFailed when the vault fails."""
    if credential.store_id is None or connection is None:
        return dict(store.get(box, credential, environment) or {}), {}
    client = connections.client(box, connection)
    own, foreign = {}, {}
    for field, ref in (((credential.refs or {}).get(environment)) or {}).items():
        if ref.get("own"):
            own[field] = client.read(environment, str(ref.get("ref") or ""))[0]
        else:
            foreign[field] = str(ref.get("ref") or "")
    return own, foreign


def write(box: SecretBox, credential: Credential, connection: SecretStore, environment: str, values: dict[str, Any],
          references: dict[str, str], foreign: dict[str, str], keys_carried: set[str], mark: str) -> dict[str, dict[str, Any]]:
    """The refs of an environment after writing its typed values as the credential's own secrets (`mark`)."""
    own_before = {field: str(ref.get("ref") or "") for field, ref in
                  (((credential.refs or {}).get(environment)) or {}).items() if ref.get("own")}
    typed = {field: str(value) for field, value in values.items() if value and value != MARK}
    written = connections.client(box, connection).put_own(environment, mark, credential.name, typed,
                                                          keys_carried, existing=own_before)
    refs: dict[str, dict[str, Any]] = {field: {"ref": ref, "own": True} for field, ref in written.items()}
    for field, value in values.items():
        if value == MARK:
            refs[field] = {"ref": references.get(field) or foreign.get(field, ""), "own": False}
    return refs


def remove_own(box: SecretBox, connection: SecretStore | None, mark: str | None, environments: list[str]) -> list[str]:
    """The credential's own secrets (`mark`) deleted from the connection; the refs of what went (for the audit;
    StoreFailed when it fails)."""
    if connection is None or not mark:
        return []
    client = connections.client(box, connection)
    gone = []
    for environment in environments:
        gone += [f"{environment}:{one.ref}" for one in client.list(environment) if one.own == mark]
        client.delete_own(environment, mark)
    return gone


def rekey(box: SecretBox, connection: SecretStore, mark: str | None, keys_carried: set[str]) -> None:
    """The credential's own secrets carry `keys_carried` now (its project or workflow changed)."""
    if not mark:
        return
    client = connections.client(box, connection)
    for environment in ("production", "uat"):
        client.rekey_own(environment, mark, keys_carried)
