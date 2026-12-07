# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/me/api-keys and /api/v1/api-keys: API keys (design of users and API keys, R7, R8, R12,
R13). The routes only call flowyard.api_keys, which decides who may do what. Every route here is
for a signed-in session only: no key manages keys (R11).

/api/v1/me/api-keys: one's own keys. POST {name} makes one, for an account that may have keys of
its own (403 otherwise) and up to the limit of active keys (422); the answer holds the whole key
as `token`, the only time anybody sees it. DELETE revokes one of one's own keys (any other: 404).

/api/v1/api-keys: every key, for the admins of the instance (anybody else gets 403
before an id is looked up). POST {name, scopes} makes a service key: scopes ["*"] reads
everything, also what later versions add, or some of "workflows:read", "executions:read",
"insights:read", "projects:read", "users:read". PATCH sets what its body names: `disabled` (true
or false) and, for a service key, `scopes`. DELETE revokes a key.

A key as JSON never holds its hash: id, kind ("personal" or "service"), name, preview (the prefix
and the first characters), scopes (null for a personal key: it reads what its owner may), owner
(null for a service key), disabled, created_at and last_used_at."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from ... import accounts, api_keys, key_selection
from ...models import User
from ...projects import FieldProblem, Invalid
from ...roles import Forbidden
from ..base import client_ip, get_db, require_user
from ..login import TOO_MANY_ATTEMPTS
from ..my_account import WRONG_PASSWORD
from . import Body, listing, timestamp

router = APIRouter(prefix="/api/v1")


class NewOwnKey(Body):
    name: str
    current_password: str = ""  # review of the audit, 1: as on My account, no key without the account's password


class NewServiceKey(Body):
    name: str
    scopes: list[str]


class KeyChanges(Body):
    """What a change sets; a key left out (or null) keeps its value."""

    disabled: bool | None = None
    scopes: list[str] | None = None


def key_json(row: api_keys.KeyRow, db: Session | None = None) -> dict[str, Any]:
    """A key as the API describes it; `limited` and, for a limited key, how many live projects and
    workflows its selection holds (design of the key selection, K8)."""
    selection = None
    if row.limited and db is not None:
        projects_count, workflows_count = key_selection.counts(db, [row.id]).get(row.id, (0, 0))
        selection = {"projects": projects_count, "workflows": workflows_count}
    return {"id": row.id, "kind": row.kind, "name": row.name, "preview": row.preview,
            "scopes": None if row.scopes is None else list(row.scopes),
            "owner": None if row.owner_id is None else {"id": row.owner_id, "name": row.owner_name},
            "disabled": row.disabled, "limited": row.limited, "selection": selection,
            "created_at": timestamp(row.created_at),
            "last_used_at": timestamp(row.last_used_at) if row.last_used_at else None}


@router.get("/me/api-keys")
def list_own_keys(user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([key_json(row, db) for row in api_keys.list_own(db, user)])


@router.post("/me/api-keys", status_code=201)
def create_own_key(request: Request, body: NewOwnKey, user: User = Depends(require_user),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    if not api_keys.may_own_keys(db, user):  # first: who may have none learns that, not that a password is wrong
        raise Forbidden(api_keys.OWN_KEYS_FORBIDDEN)
    right = accounts.confirm_password(request.app.state.throttle, user, body.current_password, client_ip(request))
    if right is None:
        raise HTTPException(status_code=429, detail=TOO_MANY_ATTEMPTS)
    if not right:
        raise Invalid([FieldProblem("current_password", WRONG_PASSWORD)])
    key, token = api_keys.create_personal(db, user, name=body.name, ip=client_ip(request))
    db.commit()
    return {**key_json(api_keys.describe(db, key), db), "token": token}


@router.delete("/me/api-keys/{key_id}", status_code=204)
def revoke_own_key(request: Request, key_id: int, user: User = Depends(require_user),
                   db: Session = Depends(get_db)) -> Response:
    api_keys.revoke(db, user, key_id, own=True, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)


@router.get("/api-keys")
def list_keys(user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return listing([key_json(row, db) for row in api_keys.list_all(db, user)])


@router.post("/api-keys", status_code=201)
def create_service_key(request: Request, body: NewServiceKey, user: User = Depends(require_user),
                       db: Session = Depends(get_db)) -> dict[str, Any]:
    key, token = api_keys.create_service(db, user, name=body.name, scopes=body.scopes, ip=client_ip(request))
    db.commit()
    return {**key_json(api_keys.describe(db, key), db), "token": token}


@router.patch("/api-keys/{key_id}")
def change_key(request: Request, key_id: int, body: KeyChanges, user: User = Depends(require_user),
               db: Session = Depends(get_db)) -> dict[str, Any]:
    row = api_keys.get(db, user, key_id)  # only an admin, before anything (also for an empty body)
    ip, problems = client_ip(request), []
    if body.scopes is not None:
        try:
            row = api_keys.set_scopes(db, user, key_id, body.scopes, ip=ip)
        except Invalid as refused:  # the next value is still checked; nothing is committed
            problems += refused.problems
    if body.disabled is not None:
        row = (api_keys.disable if body.disabled else api_keys.enable)(db, user, key_id, ip=ip)
    if problems:
        raise Invalid(problems)
    db.commit()
    return key_json(row, db)


@router.delete("/api-keys/{key_id}", status_code=204)
def revoke_key(request: Request, key_id: int, user: User = Depends(require_user),
               db: Session = Depends(get_db)) -> Response:
    api_keys.revoke(db, user, key_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)
