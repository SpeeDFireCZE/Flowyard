# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Email (the owner, 3. 12.): the instance's own mail server (flowyard.mail), Send a test email and Turn
off. The password never comes back to the page: a stored one shows as stored, an empty field keeps it."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import mail
from ...i18n_keys import N_
from ...models import User
from ...projects import Invalid
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, problems_of
from . import page

router = APIRouter()
NOT_SET = N_("Set the mail server first.")
TEST_FAILED = N_("The test email was not sent: {detail}")


@page.section("email")
def email_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    return {"mail": mail.config(db), "mail_securities": mail.SECURITIES, "test_to": user.email,
            # links of invitations and forgotten passwords take it (review of 3. 12., 8)
            "public_url_set": bool(request.app.state.settings.public_origin)}


def _back(code: str) -> Response:
    return RedirectResponse(f"/settings?section=email&saved={code}", status_code=303)


@router.post("/settings/email")
async def save_email(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                     db: Session = Depends(get_db)) -> Response:
    form = {key: str(value) for key, value in (await request.form()).items() if key != "csrf_token"}
    before = mail.config(db)
    try:
        after = mail.save(db, user, form, box=request.app.state.secret_box, ip=client_ip(request))
    except Invalid as refused:
        shown = {key: value for key, value in form.items() if key != "password"}  # never back to the page
        return page.settings_page(request, db, user, "email", problems=problems_of(refused), status_code=422,
                                  form={"card": "email", **shown})
    db.commit()
    return _back("email_saved" if after != before or form.get("password") else NOTHING_CHANGED)


@router.post("/settings/email/test")
def test_email(request: Request, _csrf: None = Depends(require_csrf), to: str = Form(""),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    def refused(problems: list[Problem]) -> Response:
        return page.settings_page(request, db, user, "email", problems=problems, status_code=422,
                                  form={"card": "test", "to": to})
    if mail.config(db) is None:
        return refused([Problem(NOT_SET, field="to")])
    try:
        letter = mail.test_letter(db, user, to, ip=client_ip(request))
    except Invalid as wrong:
        return refused(problems_of(wrong))
    db.commit()  # audited, sent or not; no write waits for the mail server (review of 3. 12., 2)
    try:
        mail.deliver(db, letter, box=request.app.state.secret_box)
    except mail.NotConfigured:
        return refused([Problem(NOT_SET, field="to")])
    except mail.MailFailed as failed:
        return refused([Problem(TEST_FAILED, field="to", values={"detail": failed.detail})])
    return _back("email_tested")


@router.post("/settings/email/off")
def turn_off_email(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                   db: Session = Depends(get_db)) -> Response:
    mail.turn_off(db, user, ip=client_ip(request))
    db.commit()
    return _back("email_turned_off")
