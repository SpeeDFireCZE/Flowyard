# SPDX-License-Identifier: AGPL-3.0-or-later
"""The drafts' API the maker of custom steps uses (plan 60, Task 2; custom_steps/drafts.py): read, save on a revision
(409 on another), preview (the step's type as the editor reads it, nothing registered), install, export, delete.
Sessions; who may: custom_steps/rights.py (mounted by web/custom_steps_pages.py with its section)."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from ... import i18n, nodes
from ...credentials import access
from ...custom_steps import drafts, registry, rights, store, trying
from ...models import Credential, CustomStepDraft, Project, User
from ..asking import ASKS
from ..base import DB, client_ip, require_user
from . import Body, routes

router = routes("/api/v1/custom-steps/drafts")


def require_maker(user: User = Depends(require_user)) -> User:
    """The section's and the maker's guard (web/custom_steps_pages.py uses it too)."""
    if not rights.may_make(user):
        raise StarletteHTTPException(403)
    return user


def require_installer(user: User = Depends(require_user)) -> User:
    if not rights.may_install(user):
        raise StarletteHTTPException(403)
    return user


def _problems(data: Any) -> list[dict[str, Any]]:
    return [{"part": one["part"], "message": i18n.translate_with(one["message"], None, **one["values"])}
            for one in drafts.problems(data)]


def _draft_json(draft: CustomStepDraft) -> dict[str, Any]:
    return {"id": draft.id, "revision": draft.revision, "data": draft.data, "problems": _problems(draft.data),
            "from_version": draft.from_version}


def _refused(data: Any) -> JSONResponse:
    return JSONResponse({"error": "invalid", "problems": _problems(data)}, status_code=422)


@router.get("/{draft_id}")
def read_draft(draft_id: int, user: User = Depends(require_maker), db: Session = DB) -> dict[str, Any]:
    return _draft_json(drafts.get(db, user, draft_id))


class SaveBody(Body):
    data: Any
    revision: int = Field(ge=0, le=2**31 - 1)


@router.put("/{draft_id}", response_model=None)
def save_draft(draft_id: int, body: SaveBody, user: User = Depends(require_maker),
               db: Session = DB) -> dict[str, Any] | JSONResponse:
    try:
        draft = drafts.save(db, user, draft_id, body.data, body.revision)
    except drafts.Changed:
        db.rollback()
        return JSONResponse({"error": "changed"}, status_code=409)
    db.commit()
    return _draft_json(draft)


@router.post("/{draft_id}/preview", response_model=None)
def preview(draft_id: int, user: User = Depends(require_maker),
            db: Session = DB) -> dict[str, Any] | JSONResponse:
    """The step's type as the editor reads it, built from the draft and registered nowhere."""
    draft = drafts.get(db, user, draft_id)
    if drafts.problems(draft.data):
        return _refused(draft.data)
    return {"type": nodes.describe_one(registry.node_type(draft.data))}


@router.post("/{draft_id}/install", response_model=None)
def install(request: Request, draft_id: int, user: User = Depends(require_installer),
            db: Session = DB) -> dict[str, Any] | JSONResponse:
    data = drafts.get(db, user, draft_id).data
    if drafts.problems(data):
        return _refused(data)
    row = drafts.install(db, user, draft_id, client_ip(request))
    db.commit()
    registry.refresh(db)  # after the commit (review of plans 55-59, M9)
    summary = store.summary(row.data)
    return {"installed": {"id": row.step_id, "version": row.version},
            "summary": {"hosts": summary["hosts"], "operations": summary["operations"],
                        "credential": summary["credential"]}}


@router.get("/{draft_id}/export")
def export(draft_id: int, user: User = Depends(require_maker), db: Session = DB) -> Response:
    from ..custom_steps_pages import file_answer

    return file_answer(drafts.get(db, user, draft_id).data)


@router.delete("/{draft_id}", status_code=204)
def delete(draft_id: int, user: User = Depends(require_maker), db: Session = DB) -> Response:
    drafts.delete(db, user, draft_id)
    db.commit()
    return Response(status_code=204)


@router.get("/{draft_id}/credentials")
def credentials(draft_id: int, user: User = Depends(require_maker), db: Session = DB) -> dict[str, Any]:
    """The credentials Try may take: of the draft's kind, a project's (never one workflow's), ones the person may
    use."""
    credential = drafts.get(db, user, draft_id).data.get("credential")
    kind = credential.get("kind") if isinstance(credential, dict) else None  # a draft is whatever was typed (M1)
    if not isinstance(kind, str) or not kind:
        return {"credentials": []}
    found = db.execute(select(Credential, Project).join(Project, Project.id == Credential.project_id).where(
        Credential.type == kind, Credential.workflow_id.is_(None), Project.deleted_at.is_(None))
        .order_by(Credential.name, Credential.id)).all()
    rights = access.rights(db, user, [credential for credential, _project in found])
    return {"credentials": [{"id": credential.id, "name": credential.name, "project": project.name}
                            for credential, project in found if rights[credential.id][0]]}


class TryBody(Body):
    operation: str
    params: dict[str, Any] = {}
    item: Any = {}
    credential_id: int | None = None


@router.post("/{draft_id}/try")
def try_draft(request: Request, draft_id: int, body: TryBody, user: User = Depends(require_maker),
              _asks: None = ASKS, db: Session = DB) -> dict[str, Any]:
    """One operation run once, now (custom_steps/trying.py); audited, nothing else kept."""
    draft = drafts.get(db, user, draft_id)
    found = trying.try_operation(db, request.app.state.database, request.app.state.secret_box, user, draft.data,
                                 body.operation, body.params, body.item, body.credential_id)
    db.commit()
    return found
