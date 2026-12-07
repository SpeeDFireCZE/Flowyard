# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connect of an OAuth2 credential (plan 45; credentials/oauth2.py): POST /credentials/<id>/oauth2/connect goes to
the provider's page; the provider sends the person back to GET /credentials/oauth2/callback, where the code is
changed for the tokens (kept encrypted) and the person returns to the credential's page. Included before the
credentials' pages: /credentials/oauth2/... is never a credential's id."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ..credentials import oauth2, runtime, service
from ..engine import StepFailed
from ..models import Credential, User
from .base import _error_page, get_db, require_csrf, require_user

router = APIRouter()


def _values_of(db: Session, request: Request, actor: User):
    def read(credential: Credential, environment: str) -> dict:
        try:
            return dict(runtime.values_for(db, request.app.state.secret_box, actor, environment, credential.id,
                                           credential.workflow_id))
        except StepFailed as failed:
            raise oauth2.OAuthFailed(failed.message, failed.values) from None
    return read


@router.get("/credentials/oauth2/callback")
def callback(request: Request, state: str = "", code: str = "", error: str = "", user: User = Depends(require_user),
             db: Session = Depends(get_db)) -> Response:
    try:
        found = oauth2.read_state(request.app.state.secret_box, state, user)
    except oauth2.OAuthFailed as failed:
        return _error_page(request, 400, failed.key)
    if error or not code:
        return RedirectResponse(f"/credentials/{found['c']}?oauth=refused", status_code=303)
    try:
        credential = oauth2.finish(db, request.app.state.secret_box, user, state, code,
                                   request.app.state.settings.public_origin, _values_of(db, request, user))
    except oauth2.OAuthFailed:
        db.rollback()
        return RedirectResponse(f"/credentials/{found['c']}?oauth=refused", status_code=303)
    db.commit()
    return RedirectResponse(f"/credentials/{credential.id}?saved=oauth_connected", status_code=303)


@router.post("/credentials/{credential_id}/oauth2/connect")
def connect(request: Request, credential_id: int, environment: str = Form("production"),
            _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
            db: Session = Depends(get_db)) -> Response:
    from .credentials import one_page
    from .forms import Problem

    credential = service.get_visible(db, user, credential_id)
    environment = "uat" if environment == "uat" else "production"
    try:
        values = _values_of(db, request, user)(credential, environment)
        address = oauth2.connect_url(db, request.app.state.secret_box, user, credential, environment,
                                     request.app.state.settings.public_origin, values)
    except oauth2.OAuthFailed as failed:
        return one_page(request, db, user, credential_id, problems=[Problem(failed.key, values=failed.values)],
                        status_code=422)
    return RedirectResponse(address, status_code=303)
