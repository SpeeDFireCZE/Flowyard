# SPDX-License-Identifier: AGPL-3.0-or-later
"""The pages of a forgotten password and of a link to set a password (spec
2026-12-03-flowyard-invitations-and-forgotten-password-design.md; flowyard.password_links): before sign-in, with the
CSRF of forms before sign-in. The forgotten password says the same to every address; a link's page sends no referrer
(its address holds the token); a password set goes to sign-in, signed in nowhere."""
from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from .. import accounts, password_links
from ..models import User
from ..projects import Invalid
from .base import DB, client_ip, render_anonymous_form, require_pre_session_csrf
from .forms import problems_of

router = APIRouter()


def _on(request: Request, db: Session) -> str:
    """The public address the links take; 404 while links cannot be sent (no mail server or no public address)."""
    origin = request.app.state.settings.public_origin
    if not password_links.available(db, origin):
        raise HTTPException(404)
    return origin


@router.get("/password/forgot")
def forgot_page(request: Request, db: Session = DB) -> Response:
    _on(request, db)
    return render_anonymous_form(request, "password_forgot.html", {"problems": [], "values": {}})


@router.post("/password/forgot")
def forgot_submit(request: Request, later: BackgroundTasks, _csrf: None = Depends(require_pre_session_csrf),
                  email: str = Form(""), db: Session = DB) -> Response:
    """Everything after the answer, which is the same for every address, its time too (review of 3. 12., 1)."""
    origin, state = _on(request, db), request.app.state
    later.add_task(password_links.forgot, state.database, state.askings, email, public_origin=origin,
                   ip=client_ip(request), box=state.secret_box)
    return RedirectResponse("/login?saved=password_link_sent", status_code=303)


def _link_page(request: Request, db: Session, token: str, problems: list, status_code: int = 200) -> Response:
    """The page of a link; 410 when it no longer works."""
    link = password_links.find(db, token)
    user = db.get(User, link.user_id) if link is not None else None
    response = render_anonymous_form(request, "password_set.html",
                                     {"problems": problems, "token": token, "gone": link is None,
                                      "email": user.email if user else "",  # for password managers: whose it is
                                      "min_password_length": accounts.MIN_PASSWORD_LENGTH},
                                     410 if link is None else status_code)
    response.headers["Referrer-Policy"] = "no-referrer"  # its address holds the token
    return response


@router.get("/password/set")
def set_page(request: Request, token: str = "", db: Session = DB) -> Response:
    return _link_page(request, db, token, [])


@router.post("/password/set")
def set_submit(request: Request, _csrf: None = Depends(require_pre_session_csrf), token: str = Form(""),
               password: str = Form(""), again: str = Form(""), db: Session = DB) -> Response:
    try:
        user = password_links.use(db, token, password, again, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        return _link_page(request, db, token, problems_of(refused), 422)
    if user is None:
        return _link_page(request, db, token, [])
    db.commit()
    return RedirectResponse("/login?saved=password_set_from_link", status_code=303)
