# SPDX-License-Identifier: AGPL-3.0-or-later
"""The forms of the dialog Variables of a project's page (plan 36; flowyard/variables.py): New variable, a variable's
Save and Delete. Each goes back to the project's page with its toast and the dialog open; a refused form shows the
page again with the dialog open, what was typed and the problem at its field. Rights are the service's: a refusal is
403 (a member who may not), 404 (no member)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from .. import variables
from ..models import User
from .base import DB, client_ip, require_csrf, require_user
from .forms import NOTHING_CHANGED, problems_of
from .overview import with_saved
from .projects import _came_from, project_page

router = APIRouter()


def _back(back: str, code: str) -> RedirectResponse:
    return RedirectResponse(with_saved(back, code) + "#variables", status_code=303)


def _typed(variable_name: str = Form(""), variable_type: str = Form("text"), variable_production: str = Form(""),
           variable_uat_same: str = Form(""), variable_uat: str = Form(""),
           variable_comment: str = Form("")) -> dict[str, str]:
    return {"name": variable_name, "type": variable_type, "production": variable_production, "uat": variable_uat,
            "uat_same": variable_uat_same, "comment": variable_comment}


def _refused(request: Request, db: Session, user: User, project_id: int, params: dict[str, str],
             refused: variables.Invalid, form: int | str, typed: dict[str, str]) -> Response:
    """The page with the `form` open ("new", or a variable's id) and what was typed. A value a run changed meanwhile is
    told (variables.CHANGED_SINCE) and counts as shown now, so a second Save puts the person's in its place."""
    db.rollback()
    return project_page(request, db, user, project_id, params, open_form="variables",
                        problems=problems_of(refused, prefix="variable_", suffix=f"-{form}"),
                        typed_variable={"form": str(form), **typed}, status_code=422)


@router.post("/projects/{project_id}/variables")
def new_variable(request: Request, project_id: int, _csrf: None = Depends(require_csrf),
                 typed: dict[str, str] = Depends(_typed), next: str = Form(""),  # noqa: A002 - the form's field
                 user: User = Depends(require_user), db: Session = DB) -> Response:
    back, params = _came_from(project_id, next)
    try:
        variables.create(db, user, project_id, **{**typed, "uat_same": bool(typed["uat_same"])}, ip=client_ip(request))
    except variables.Invalid as refused:
        return _refused(request, db, user, project_id, params, refused, "new", typed)
    db.commit()
    return _back(back, "variable_created")


@router.post("/projects/{project_id}/variables/{variable_id}")
def save_variable(request: Request, project_id: int, variable_id: int, _csrf: None = Depends(require_csrf),
                  typed: dict[str, str] = Depends(_typed), shown: str = Form(""),
                  shown_production: str = Form(""), shown_uat: str = Form(""), shown_uat_same: str = Form(""),
                  next: str = Form(""),  # noqa: A002 - the form's field
                  user: User = Depends(require_user), db: Session = DB) -> Response:
    """`shown_…`: the values as the form showed them (it says so by `shown`: FastAPI gives an empty field as a missing
    one); the runs write them meanwhile, and what the person left as it was stays as the runs have it."""
    back, params = _came_from(project_id, next)
    if variables.get(db, variable_id).project_id != project_id:
        raise variables.NotFound()
    same = bool(typed["uat_same"])
    if shown and bool(shown_uat_same) == same:
        same = variables.KEEP
    try:
        changed = variables.update(db, user, variable_id, **{**typed, "uat_same": same}, ip=client_ip(request),
                                   shown={"production": shown_production, "uat": shown_uat} if shown else None)
    except variables.Invalid as refused:
        return _refused(request, db, user, project_id, params, refused, variable_id, typed)
    db.commit()
    return _back(back, "variable_saved" if changed else NOTHING_CHANGED)


@router.post("/projects/{project_id}/variables/{variable_id}/delete")
def delete_variable(request: Request, project_id: int, variable_id: int, _csrf: None = Depends(require_csrf),
                    next: str = Form(""),  # noqa: A002 - the form's field
                    user: User = Depends(require_user), db: Session = DB) -> Response:
    back, _params = _came_from(project_id, next)
    if variables.get(db, variable_id).project_id != project_id:
        raise variables.NotFound()
    variables.delete(db, user, variable_id, ip=client_ip(request))
    db.commit()
    return _back(back, "variable_deleted")
