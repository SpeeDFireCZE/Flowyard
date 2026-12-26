# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connect of an OAuth2 credential (plan 45; credentials/oauth2.py): POST /credentials/<id>/oauth2/connect answers a page
that goes on to the provider's by itself, not a redirect: Chromium stops one of a form to another site (the pages'
form-action 'self' holds for it too), so Connect did nothing there (audit of 24. 12. 2026). The provider sends the
person back to GET /credentials/oauth2/callback, where the code is changed for the tokens (kept encrypted), and they are
back on the credential's page, with why when it did not work. Included before the credentials' pages:
/credentials/oauth2/... is never a credential's id."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ..credentials import oauth2, runtime, service
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import User
from .asking import ASKS
from .base import DB, error_response, render, require_csrf, require_user
from .credentials import one_page
from .forms import Problem

router = APIRouter()
log = logging.getLogger("flowyard.web")

PROVIDER_REFUSED = N_("The provider did not connect it: {detail}")


def _values(request: Request, db: Session, user: User, credential_id: int, environment: str) -> runtime.Values:
    """The credential's values, for one who manages it; the session is let go before a vault is asked."""
    credential = service.managed(db, user, credential_id)
    try:
        read = runtime.reader(db, request.app.state.secret_box, user, environment, credential.id, credential.workflow_id)
        db.commit()
        return read()
    except StepFailed as failed:
        raise oauth2.OAuthFailed(failed.message, failed.values) from None


def _refused(request: Request, db: Session, user: User, credential_id: int, key: str, values: dict[str, Any]) -> Response:
    """The credential's page with why, which the log says too: whoever sees "it did not work" has to find out."""
    log.warning("connecting the OAuth2 credential %s failed: %s", credential_id, StepFailed(key, **values).words())
    return one_page(request, db, user, credential_id, problems=[Problem(key, values=values)], status_code=422)


@router.get("/credentials/oauth2/callback")
def callback(request: Request, state: str = "", code: str = "", error: str = "", error_description: str = "",
             user: User = Depends(require_user), _asks: None = ASKS, db: Session = DB) -> Response:
    box = request.app.state.secret_box
    try:
        back = oauth2.take_state(box, state, user)
    except oauth2.OAuthFailed as failed:
        return error_response(request, 400, failed.key)
    if error or not code:
        return _refused(request, db, user, back.credential_id, PROVIDER_REFUSED,
                        {"detail": (error_description or error or "no code")[:200]})
    try:
        oauth2.finish(request.app.state.database, box, user.id, back, code, request.app.state.settings.public_origin,
                      _values(request, db, user, back.credential_id, back.environment))
    except oauth2.OAuthFailed as failed:
        return _refused(request, db, user, back.credential_id, failed.key, failed.values)
    return RedirectResponse(f"/credentials/{back.credential_id}?saved=oauth_connected", status_code=303)


@router.post("/credentials/{credential_id}/oauth2/connect")
def connect(request: Request, credential_id: int, environment: str = Form("production"),
            _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
            _asks: None = ASKS, db: Session = DB) -> Response:
    try:
        values = _values(request, db, user, credential_id, "uat" if environment == "uat" else "production")
        address = oauth2.connect_url(request.app.state.secret_box, user, credential_id,
                                     request.app.state.settings.public_origin, values)
    except oauth2.OAuthFailed as failed:
        return _refused(request, db, user, credential_id, failed.key, failed.values)
    return render(request, "going_on.html", {"section": "credentials", "name": values.name, "address": address})
