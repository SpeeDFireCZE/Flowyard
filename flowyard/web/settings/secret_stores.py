# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Secret stores (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2): the
connections to Infisical and Vault, New, Edit, Test and Delete, for the admins of the instance. How Flowyard
signs in there is never on the page: a field left empty keeps it."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import instance_settings
from ...models import User
from ...projects import Invalid
from ...secrets import connections
from ...secrets.base import StoreFailed, words
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import opened_dialog, problems_of
from . import page

router = APIRouter()
KIND_NAMES = {"infisical": "Infisical", "vault": "HashiCorp Vault", "aws": "AWS Secrets Manager",
              "azure": "Azure Key Vault"}  # plan 46
FIELDS = {"name": "name", "kind": "kind", **{field: field for kinds in connections.FIELDS.values() for field in kinds}}


@page.section("secret-stores")
def stores_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    found = connections.list_stores(db)
    return {"stores": {"rows": [connections.view(store) for store in found],
                       "kinds": list(KIND_NAMES.items()), "kind_names": KIND_NAMES,
                       "test": getattr(request.state, "store_test", None),
                       # where a new credential keeps its values, and whether people choose (the owner, 7. 12.)
                       "places": [("", "Flowyard"), *((str(store.id), store.name) for store in found)],
                       "default": str(instance_settings.credential_store_default(db) or ""),
                       "locked": instance_settings.credential_store_locked(db)}}


def _values(form: Any) -> dict[str, str]:
    return {field: str(form.get(field) or "") for kinds in connections.FIELDS.values() for field in kinds}


def _back(code: str, anchor: str = "stores") -> Response:
    return RedirectResponse(f"/settings?section=secret-stores&saved={code}#{anchor}", status_code=303)


def _refused(request: Request, db: Session, user: User, refused: Invalid, dialog: str, form: dict[str, Any]) -> Response:
    db.rollback()
    problems = problems_of(refused, FIELDS)
    return page.settings_page(request, db, user, "secret-stores", problems=problems, status_code=422, form=form,
                              open_form=opened_dialog(dialog, problems))


@router.post("/settings/secret-stores/policy")
async def credential_place(request: Request, _csrf: None = Depends(require_csrf),
                           user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """Where a new credential keeps its values, and whether people may choose another place (the owner, 7. 12.)."""
    form = await request.form()
    chosen = str(form.get("store") or "")
    try:
        instance_settings.set_credential_store_policy(
            db, int(chosen) if chosen.isascii() and chosen.isdigit() else None, locked=form.get("locked") == "on",
            actor=user, ip=client_ip(request))
    except ValueError:
        return _back("credential_place_gone", "credential-place")
    db.commit()
    return _back("credential_place_saved", "credential-place")


@router.post("/settings/secret-stores")
async def create(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                 db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    try:
        made = connections.create(db, user, request.app.state.secret_box, name=str(form.get("name") or ""),
                                  kind=str(form.get("kind") or ""), values=_values(form), ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, "new-store", {**_values(form), "name": str(form.get("name") or ""),
                                                                 "kind": str(form.get("kind") or "")})
    db.commit()
    return _back("secret_store_created", f"store-{made.id}")


@router.post("/settings/secret-stores/{store_id}")
async def update(request: Request, store_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    form = await request.form()
    try:
        connections.update(db, user, request.app.state.secret_box, store_id, name=str(form.get("name") or ""),
                           values=_values(form), ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, f"store-{store_id}-edit",
                        {**_values(form), "name": str(form.get("name") or ""), "editing": store_id})
    db.commit()
    return _back("secret_store_saved", f"store-{store_id}")


@router.post("/settings/secret-stores/{store_id}/test")
def test(request: Request, store_id: int, _csrf: None = Depends(require_csrf),
         user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        connections.test(db, user, request.app.state.secret_box, store_id, ip=client_ip(request))
        request.state.store_test = {"id": store_id, "works": True}
    except StoreFailed as failed:
        request.state.store_test = {"id": store_id, "works": False, "words": words(failed)}  # its step, the vault's words
    db.commit()  # the test is audited whether it worked or not
    return page.settings_page(request, db, user, "secret-stores")


@router.post("/settings/secret-stores/{store_id}/delete")
def delete(request: Request, store_id: int, _csrf: None = Depends(require_csrf),
           user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        connections.delete(db, user, store_id, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, f"store-{store_id}-delete", {})
    db.commit()
    return _back("secret_store_deleted")
