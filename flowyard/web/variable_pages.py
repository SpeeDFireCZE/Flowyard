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
from .base import client_ip, get_db, require_csrf, require_user
from .forms import problems_of
from .overview import with_saved
from .projects import _came_from, project_page

router = APIRouter()

FIELDS = {"name": "variable_name", "type": "variable_type", "production": "variable_production",
          "uat": "variable_uat", "comment": "variable_comment"}


def _back(back: str, code: str) -> RedirectResponse:
    return RedirectResponse(with_saved(back, code) + "#variables", status_code=303)


def _refused(request: Request, db: Session, user: User, project_id: int, params: dict[str, str],
             refused: variables.Invalid, typed: dict[str, str]) -> Response:
    db.rollback()
    at_fields = {field: f"{name}-{typed['form']}" for field, name in FIELDS.items()}  # the form's own fields
    return project_page(request, db, user, project_id, params, problems=problems_of(refused, at_fields),
                        open_form="variables", typed_variable=typed, status_code=422)


@router.post("/projects/{project_id}/variables")
def new_variable(request: Request, project_id: int, _csrf: None = Depends(require_csrf),
                 variable_name: str = Form(""), variable_type: str = Form("text"), variable_production: str = Form(""),
                 variable_uat_same: str = Form(""), variable_uat: str = Form(""), variable_comment: str = Form(""),
                 next: str = Form(""),  # noqa: A002 - the form's field
                 user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    back, params = _came_from(project_id, next)
    typed = {"form": "new", "name": variable_name, "type": variable_type, "production": variable_production,
             "uat_same": variable_uat_same, "uat": variable_uat, "comment": variable_comment}
    try:
        variables.create(db, user, project_id, name=variable_name, type=variable_type, production=variable_production,
                         uat=variable_uat, uat_same=bool(variable_uat_same), comment=variable_comment,
                         ip=client_ip(request))
    except variables.Invalid as refused:
        return _refused(request, db, user, project_id, params, refused, typed)
    db.commit()
    return _back(back, "variable_created")


@router.post("/projects/{project_id}/variables/{variable_id}")
def save_variable(request: Request, project_id: int, variable_id: int, _csrf: None = Depends(require_csrf),
                  variable_name: str = Form(""), variable_type: str = Form("text"),
                  variable_production: str = Form(""), variable_uat_same: str = Form(""),
                  variable_uat: str = Form(""), variable_comment: str = Form(""),
                  next: str = Form(""),  # noqa: A002 - the form's field
                  user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    back, params = _came_from(project_id, next)
    if variables.get(db, variable_id).project_id != project_id:
        raise variables.NotFound()
    typed = {"form": str(variable_id), "name": variable_name, "type": variable_type,
             "production": variable_production, "uat_same": variable_uat_same, "uat": variable_uat,
             "comment": variable_comment}
    try:
        variables.update(db, user, variable_id, name=variable_name, type=variable_type,
                         production=variable_production, uat=variable_uat, uat_same=bool(variable_uat_same),
                         comment=variable_comment, ip=client_ip(request))
    except variables.Invalid as refused:
        return _refused(request, db, user, project_id, params, refused, typed)
    db.commit()
    return _back(back, "variable_saved")


@router.post("/projects/{project_id}/variables/{variable_id}/delete")
def delete_variable(request: Request, project_id: int, variable_id: int, _csrf: None = Depends(require_csrf),
                    next: str = Form(""),  # noqa: A002 - the form's field
                    user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    back, _params = _came_from(project_id, next)
    if variables.get(db, variable_id).project_id != project_id:
        raise variables.NotFound()
    variables.delete(db, user, variable_id, ip=client_ip(request))
    db.commit()
    return _back(back, "variable_deleted")
