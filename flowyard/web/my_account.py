# SPDX-License-Identifier: AGPL-3.0-or-later
"""My account: one's own language, theme, password and API keys, and the /api/v1/me endpoints.

The card API keys (design of users and API keys, section 5, R7, R8, R13) lists one's own keys with
New key and Revoke, for an account that may have keys of its own (api_keys.may_own_keys). An account
that lost the right but still has keys sees them, learns why they don't work and may revoke them; an
account from a directory learns that it can't have them yet; anybody else sees no card. A new key
is shown once: the form redirects with ?key=<handle> and the page takes the key from the server's
memory (web/secrets.py)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from .. import (accounts, api_keys, audit, i18n, instance_settings, key_selection, password_links, preferences,
               web_sessions)
from ..i18n_keys import N_
from ..models import ALL_SCOPES, MAX_API_KEY_NAME, THEMES, ApiKey, User, UserSession, utcnow
from ..projects import Invalid
from . import agents
from .base import (DB, LoginRequired, client_ip, effective_theme, render, require_csrf, require_user, safe_next,
                   set_session_cookie)
from .forms import Problem, cards, opened_dialog, problems_of
from .login import TOO_MANY_ATTEMPTS
from .overview import exact_time, number, relative_time
from .secrets import hold_secret, take_new_key
from .key_texts import SCOPE_CHOICES, SCOPE_NAMES, chosen_ids, chosen_rights, selection_text

router = APIRouter()

SHOWN_SIGN_INS = 50
UNKNOWN_LANGUAGE = N_("Unknown language.")
UNKNOWN_THEME = N_("Unknown theme.")
UNKNOWN_SIDEBAR = N_("Choose how the side panel looks.")
UNKNOWN_MOTION = N_("Choose whether things move.")
UNKNOWN_BACKDROP = N_("Choose how the background looks.")
WRONG_PASSWORD = N_("The current password is not right.")
# Where an account comes from (User.auth_source), as the Profile card names it.
AUTH_SOURCE_NAMES = {"local": N_("Local account"), "ldap": N_("Directory (LDAP)"),
                     "oidc": N_("Single sign-on (OIDC)")}


# What a key of one's own reads (design of the key selection, K1): the areas are Settings → API's.
OWN_MODE_CHOICES = (("all", N_("Everything I can read"), N_("What you may read, also what you may read later.")),
                    ("selected", N_("Only selected"), N_("Only the areas ticked below, and the projects and workflows "
                                                         "ticked under them.")))
EVERYTHING_YOU_MAY = N_("everything you may")


def _reads(row: api_keys.KeyRow, counts: dict[int, tuple[int, int]]) -> str:
    """What the key reads, for its row: everything one may, or its areas and selection (K8)."""
    scopes = list(row.scopes or ())
    if not scopes or scopes == [ALL_SCOPES]:
        text = i18n.translate(EVERYTHING_YOU_MAY)
    else:
        text = ", ".join(i18n.translate(SCOPE_NAMES[scope]) for scope in scopes if scope in SCOPE_NAMES)
    return text + (selection_text(counts.get(row.id, (0, 0))) if row.limited else "")


def _own_keys(request: Request, db: Session, user: User) -> dict[str, Any]:
    """What the card API keys shows (keys_card False: no card)."""
    may = api_keys.may_own_keys(db, user)
    rows = api_keys.list_own(db, user)
    counts = key_selection.counts(db, [row.id for row in rows if row.limited])
    own, zone = [], instance_settings.time_zone(db)
    for row in rows:
        scopes = list(row.scopes or ())
        projects, workflows = key_selection.chosen(db, row.id)
        stored = db.get(ApiKey, row.id) if row.limited else None
        own.append({"row": row, "reads": _reads(row, counts), "created": relative_time(row.created_at, zone),
                    "last_used": relative_time(row.last_used_at, zone) if row.last_used_at else
                    i18n.translate(N_("never#used")),
                    "mode": "selected" if scopes and scopes != [ALL_SCOPES] or row.limited else "all",
                    "scopes": [] if scopes == [ALL_SCOPES] else scopes, "projects": projects, "workflows": workflows,
                    "nothing_left": row.limited and not projects and not workflows,
                    "hidden": key_selection.hidden(db, user, stored) if row.limited and stored is not None else 0})
    # The Rights dialog of one key only, the one the address names (?key_rights=<id>) or the refused form's:
    # each holds the whole list of projects and workflows (review M14).
    named = number(request.query_params.get("key_rights")) or number(str(request.path_params.get("key_id") or ""))
    return {"keys_card": may or bool(own) or user.auth_source != "local", "may_own_keys": may, "own_keys": own,
            "rights_of": named,
            "own_key_limit": instance_settings.api_own_key_limit(db), "new_key": take_new_key(request, db, user, "account"),
            "max_key_name": MAX_API_KEY_NAME, "own_mode_choices": cards(OWN_MODE_CHOICES),
            "scope_choices": cards(SCOPE_CHOICES),
            "selectable": api_keys.selectable(db, user, "personal") if may else []}


def _page(request: Request, user: User, db: Session, problems: list[Problem] | None = None,
          status_code: int = 200, *, open_form: str | None = None, form: dict[str, Any] | None = None) -> Response:
    chosen = preferences.own(db, user)
    return render(request, "my_account.html", {
        "section": "account", "user": user, "problems": problems or [],
        "auth_source_name": AUTH_SOURCE_NAMES.get(user.auth_source, user.auth_source),
        "user_theme": effective_theme(user.theme),
        "user_sidebar": chosen["sidebar"] or "default",  # plan 51
        "instance_sidebar": instance_settings.sidebar_default(db),
        "user_motion": chosen["motion"] or "default",  # the owner, 7. 12.
        "user_backdrop": chosen["backdrop"] or "default",
        "instance_language": i18n.LANGUAGES[instance_settings.instance_language(db)],
        "min_password_length": accounts.MIN_PASSWORD_LENGTH, **_own_keys(request, db, user),
        **_sign_ins(request, db, user),
        "open_form": open_form, "form": form or {},
    }, status_code)


def _sign_ins(request: Request, db: Session, user: User) -> dict[str, Any]:
    """Where the person is signed in (plan 86): this browser first, as it asks now, then the others, the one used last
    first."""
    zone, own_id = instance_settings.time_zone(db), request.state.session_id

    def moment(at: datetime | None) -> dict[str, str] | None:
        return {"text": relative_time(at, zone), "exact": exact_time(at, zone)} if at else None

    def shown(row: UserSession) -> dict[str, Any]:
        agent, ip, seen = row.agent, row.ip, row.seen_at
        if row.id == own_id:
            agent, ip, seen = request.headers.get("user-agent"), client_ip(request), utcnow()
        return {"id": row.id, "here": row.id == own_id, "browser": agents.name_of(agent), "address": ip or "—",
                "began": moment(row.created_at), "seen": moment(seen)}

    rows = sorted(web_sessions.of_user(db, user.id), key=lambda row: row.id != own_id)
    listed = [shown(row) for row in rows[:SHOWN_SIGN_INS]]
    return {"sign_ins": listed, "unlisted_sign_ins": len(rows) - len(listed)}


def _choose(db: Session, user: User, field: str, value: str | None, ip: str) -> None:
    """One's own `language` or `theme`; the stored value again (a card saved unchanged) writes and records nothing."""
    previous = getattr(user, field)
    if previous == value:
        return
    setattr(user, field, value)
    audit.record(db, f"user.{field}_changed", actor=user, target_type="user", target_id=user.id,
                 details={"from": previous, "to": value}, ip=ip)


def _me(user: User, db: Session) -> dict[str, Any]:
    effective = user.language if user.language in i18n.LANGUAGES else instance_settings.instance_language(db)
    return {"id": user.id, "email": user.email, "name": user.name, "instance_role": user.instance_role,
            "language": user.language, "effective_language": effective,
            "theme": user.theme, "effective_theme": effective_theme(user.theme)}


@router.get("/account")
def my_account(request: Request, user: User = Depends(require_user), db: Session = DB) -> Response:
    return _page(request, user, db)


@router.post("/account/language")
def account_language(request: Request, _csrf: None = Depends(require_csrf), language: str = Form(""),
                     user: User = Depends(require_user), db: Session = DB) -> Response:
    if language and language not in i18n.LANGUAGES:
        return _page(request, user, db, [Problem(UNKNOWN_LANGUAGE, field="language")], 422)
    _choose(db, user, "language", language or None, client_ip(request))
    db.commit()
    return RedirectResponse("/account?saved=language", status_code=303)


def _save_look(request: Request, user: User, db: Session, field: str, value: str, refused: str,
               back: str | None = None) -> Response:
    """One of the account's own looks (`field`: of preferences.CHOICES): "default" leaves it to the instance or the
    page, another value that is none of its choices is refused; then `back`, else My account with its toast."""
    if value not in (*preferences.CHOICES[field], "default"):
        return _page(request, user, db, [Problem(refused, field=field)], 422)
    preferences.choose(db, user, field, None if value == "default" else value, ip=client_ip(request))
    db.commit()
    return RedirectResponse(back or f"/account?saved={field}", status_code=303)


@router.post("/account/sidebar")
def account_sidebar(request: Request, _csrf: None = Depends(require_csrf), sidebar: str = Form(""),
                    next: str = Form(""), user: User = Depends(require_user),  # noqa: A002
                    db: Session = DB) -> Response:
    """The side panel folded or expanded for this account (plan 51): My account's card (default: as the instance)
    and the panel's own button, which sends the page it was on as `next` and goes back there."""
    return _save_look(request, user, db, "sidebar", sidebar, UNKNOWN_SIDEBAR, safe_next(next) if next else None)


@router.post("/account/motion")
def account_motion(request: Request, _csrf: None = Depends(require_csrf), motion: str = Form(""),
                   user: User = Depends(require_user), db: Session = DB) -> Response:
    """Motion on or off for this account, or as the system asks (the owner, 7. 12.)."""
    return _save_look(request, user, db, "motion", motion, UNKNOWN_MOTION)


@router.post("/account/backdrop")
def account_backdrop(request: Request, _csrf: None = Depends(require_csrf), backdrop: str = Form(""),
                     user: User = Depends(require_user), db: Session = DB) -> Response:
    """The background lively or calm on every page for this account, or as the page has it (the owner, 7. 12.)."""
    return _save_look(request, user, db, "backdrop", backdrop, UNKNOWN_BACKDROP)


@router.post("/account/theme")
def account_theme(request: Request, _csrf: None = Depends(require_csrf), theme: str = Form(""),
                  next: str = Form(""), user: User = Depends(require_user),  # noqa: A002
                  db: Session = DB) -> Response:
    """The theme card of My account and the quick switch at the foot of the menu, which sends
    the page it was on as `next` and goes back there (only to a path on this site)."""
    if theme not in THEMES:
        return _page(request, user, db, [Problem(UNKNOWN_THEME, field="theme")], 422)
    _choose(db, user, "theme", theme, client_ip(request))
    db.commit()
    return RedirectResponse(safe_next(next) if next else "/account?saved=theme", status_code=303)


@router.post("/account/password")
def account_password(request: Request, _csrf: None = Depends(require_csrf), current_password: str = Form(""),
                     new_password: str = Form(""), end_keys: str = Form(""), user: User = Depends(require_user),
                     db: Session = DB) -> Response:
    if user.auth_source != "local":
        raise HTTPException(403)
    # Guessing the current password (with a stolen session) is limited like sign-in.
    right = accounts.confirm_password(db, request.app.state.throttle, user, current_password, client_ip(request))
    if right is None:
        return _page(request, user, db, [Problem(TOO_MANY_ATTEMPTS)], 429)
    problems = []
    if not right:
        problems.append(Problem(WRONG_PASSWORD, field="current_password"))
    if problem := accounts.password_problem(new_password):
        problems.append(Problem(problem, field="new_password"))
    if problems:  # ticked again by itself, the next try deleted the keys somebody meant to keep (audit of 24. 12. 2026)
        return _page(request, user, db, problems, 422, form={"keep_keys": end_keys != "1"})
    hashed = accounts.hash_password(new_password)  # before anything is locked
    if not accounts.still_theirs(db, user, request.state.session_id):
        raise LoginRequired()
    user.password_hash = hashed
    password_links.forget_links(db, user.id)  # an older reset link no longer sets it (review of 3. 12., 3)
    web_sessions.revoke_user_sessions(db, user.id, keep_session_id=request.state.session_id)
    # ticked on the form by default (review of the audit, 8): whoever had the old password may have made a key
    keys = api_keys.revoke_own_keys(db, user.id) if end_keys == "1" else 0
    audit.record(db, "user.password_changed", actor=user, target_type="user", target_id=user.id,
                 details={"api_access_ended": keys} if keys else None, ip=client_ip(request))
    return _with_a_new_cookie(request, db, "password")


def _with_a_new_cookie(request: Request, db: Session, code: str) -> Response:
    """Back to My account with the session's cookie another one: whoever has a copy of the old one is out too, which
    is what a new password and Sign out everywhere else are for (audit of 24. 12. 2026)."""
    token, age = web_sessions.renew(db, request.state.session_id)
    db.commit()
    response = RedirectResponse(f"/account?saved={code}", status_code=303)
    set_session_cookie(request, response, token, max_age=age)
    return response


@router.post("/account/sessions/end-others")
def end_other_sessions(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
                       db: Session = DB) -> Response:
    """Sign out everywhere else (the owner, 13. 12.; the audit of 12. 12.: Sign out ends this browser's session only,
    and a sign-in left on a phone or somebody else's computer ended only with a new password). For every kind of
    account; this browser stays signed in, with another cookie."""
    ended = web_sessions.count_others(db, user.id, request.state.session_id)  # those still good, as the page said
    web_sessions.revoke_user_sessions(db, user.id, keep_session_id=request.state.session_id)
    if ended:
        audit.record(db, "user.sessions_revoked", actor=user, target_type="user", target_id=user.id,
                     details={"sessions_ended": ended}, ip=client_ip(request))
    return _with_a_new_cookie(request, db, "other_sessions_ended" if ended else "nothing_changed")


@router.post("/account/sessions/{session_id}/end")
def end_other_session(request: Request, session_id: str, _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
                      db: Session = DB) -> Response:
    """Sign out in one other browser (plan 86): one's own only, never this one."""
    ended = web_sessions.end_other(db, user.id, session_id, own_id=request.state.session_id)
    if ended is not None:
        with i18n.language(i18n.FALLBACK_LANGUAGE):  # as the audit log is written
            details = {"sessions_ended": 1, "browser": agents.name_of(ended.agent), "address": ended.ip}
        audit.record(db, "user.sessions_revoked", actor=user, target_type="user", target_id=user.id, details=details,
                     ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/account?saved={'session_ended' if ended else 'nothing_changed'}#sign-ins", status_code=303)


@router.post("/account/api-keys")
def create_own_key(request: Request, _csrf: None = Depends(require_csrf), key_name: str = Form(""),
                   mode: str = Form("all"), scopes: list[str] = Form([]), projects: list[str] = Form([]),
                   workflows: list[str] = Form([]), key_password: str = Form(""),
                   user: User = Depends(require_user), db: Session = DB) -> Response:
    """A key of one's own (Forbidden when the account may not have keys); shown once after the redirect. Made only
    with the account's current password (audit of 5. 12., I1): a stolen session makes no key that outlives it."""
    typed = {"key_name": key_name, "mode": mode, "scopes": scopes, "projects": chosen_ids(projects),
             "workflows": chosen_ids(workflows)}
    if user.auth_source == "local":  # any other account may have no key of its own: Forbidden below
        right = accounts.confirm_password(db, request.app.state.throttle, user, key_password, client_ip(request))
        if right is None:
            return _page(request, user, db, [Problem(TOO_MANY_ATTEMPTS)], 429)
        if not right:
            return _page(request, user, db, [Problem(WRONG_PASSWORD, field="key_password")], 422,
                         open_form="new-key", form=typed)
        if not accounts.still_theirs(db, user, request.state.session_id):
            raise LoginRequired()
    areas, project_ids, workflow_ids = chosen_rights(mode, scopes, projects, workflows, everything=None)
    try:
        _key, token = api_keys.create_personal(db, user, name=key_name, scopes=areas, project_ids=project_ids,
                                               workflow_ids=workflow_ids, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        problems = problems_of(refused, {"name": "key_name"})
        return _page(request, user, db, problems, 422, open_form=opened_dialog("new-key", problems), form=typed)
    db.commit()
    return RedirectResponse(f"/account?key={hold_secret(token, owner_id=user.id, place='account')}", status_code=303)


@router.post("/account/api-keys/{key_id}/rights")
def own_key_rights(request: Request, key_id: int, _csrf: None = Depends(require_csrf), mode: str = Form("all"),
                   scopes: list[str] = Form([]), projects: list[str] = Form([]), workflows: list[str] = Form([]),
                   user: User = Depends(require_user), db: Session = DB) -> Response:
    """What a key of one's own reads (K7); only its owner changes it (Forbidden otherwise)."""
    areas, project_ids, workflow_ids = chosen_rights(mode, scopes, projects, workflows, everything=None)
    own = api_keys.get_own(db, user, key_id)
    before = (own.scopes, own.limited, key_selection.chosen(db, key_id))
    try:
        after = api_keys.set_rights(db, user, key_id, scopes=areas, project_ids=project_ids,
                                    workflow_ids=workflow_ids, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        problems = problems_of(refused, suffix=f"-{key_id}")
        return _page(request, user, db, problems, 422, open_form=opened_dialog(f"own-key-{key_id}-rights", problems),
                     form={"mode": mode, "scopes": scopes, "projects": project_ids, "workflows": workflow_ids})
    db.commit()
    unchanged = before == (after.scopes, after.limited, key_selection.chosen(db, key_id))
    return RedirectResponse(f"/account?saved={'nothing_changed' if unchanged else 'own_key_rights_saved'}",
                            status_code=303)


@router.post("/account/api-keys/{key_id}/revoke")
def revoke_own_key(request: Request, key_id: int, _csrf: None = Depends(require_csrf),
                   user: User = Depends(require_user), db: Session = DB) -> Response:
    api_keys.revoke(db, user, key_id, own=True, ip=client_ip(request))
    db.commit()
    return RedirectResponse("/account?saved=own_key_revoked", status_code=303)


class LanguageChoice(BaseModel):
    language: str | None


class ThemeChoice(BaseModel):
    theme: str | None  # None: the default, dark


@router.get("/api/v1/me")
def api_me(request: Request, user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    return _me(user, db)


@router.put("/api/v1/me/language")
def api_me_language(request: Request, choice: LanguageChoice, user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    if choice.language is not None and choice.language not in i18n.LANGUAGES:
        raise HTTPException(422)
    _choose(db, user, "language", choice.language, client_ip(request))
    db.commit()
    return _me(user, db)


@router.put("/api/v1/me/theme")
def api_me_theme(request: Request, choice: ThemeChoice, user: User = Depends(require_user),
                 db: Session = DB) -> dict[str, Any]:
    if choice.theme is not None and choice.theme not in THEMES:
        raise HTTPException(422)
    _choose(db, user, "theme", choice.theme, client_ip(request))
    db.commit()
    return _me(user, db)
