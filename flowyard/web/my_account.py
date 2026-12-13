# SPDX-License-Identifier: AGPL-3.0-or-later
"""My account: one's own language, theme, password and API keys, and the /api/v1/me endpoints.

The card API keys (design of users and API keys, section 5, R7, R8, R13) lists one's own keys with
New key and Revoke, for an account that may have keys of its own (api_keys.may_own_keys). An account
that lost the right but still has keys sees them, learns why they don't work and may revoke them; an
account from a directory learns that it can't have them yet; anybody else sees no card. A new key
is shown once: the form redirects with ?key=<handle> and the page takes the key from the server's
memory (web/secrets.py)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from .. import (accounts, api_keys, audit, i18n, instance_settings, key_selection, password_links, preferences,
               web_sessions)
from ..i18n_keys import N_
from ..models import ALL_SCOPES, MAX_API_KEY_NAME, THEMES, ApiKey, User
from ..projects import Invalid
from .base import client_ip, effective_theme, get_db, render, require_csrf, require_user, safe_next
from .forms import Problem, opened_dialog, problems_of
from .login import TOO_MANY_ATTEMPTS
from .overview import relative_time
from .secrets import hold_secret, take_new_key
from .key_texts import SCOPE_CHOICES, SCOPE_NAMES, chosen_ids, selection_text
from .overview import number

router = APIRouter()

UNKNOWN_LANGUAGE = N_("Unknown language.")
UNKNOWN_THEME = N_("Unknown theme.")
UNKNOWN_SIDEBAR = N_("Choose how the side panel looks.")
UNKNOWN_MOTION = N_("Choose whether things move.")
UNKNOWN_BACKDROP = N_("Choose how the background looks.")
WRONG_PASSWORD = N_("The current password is not right.")
# Where an account comes from, as the Profile card names it (models.AUTH_SOURCES).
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
    own = []
    for row in rows:
        scopes = list(row.scopes or ())
        projects, workflows = key_selection.chosen(db, row.id)
        stored = db.get(ApiKey, row.id) if row.limited else None
        own.append({"row": row, "reads": _reads(row, counts), "created": relative_time(row.created_at),
                    "last_used": relative_time(row.last_used_at) if row.last_used_at else
                    i18n.translate(N_("never#used")),
                    "mode": "selected" if scopes and scopes != [ALL_SCOPES] or row.limited else "all",
                    "scopes": [] if scopes == [ALL_SCOPES] else scopes, "projects": projects, "workflows": workflows,
                    "hidden": key_selection.hidden(db, user, stored) if row.limited and stored is not None else 0})
    # The Rights dialog of one key only, the one the address names (?key_rights=<id>) or the refused form's:
    # each holds the whole list of projects and workflows (review M14).
    named = number(request.query_params.get("key_rights")) or number(str(request.path_params.get("key_id") or ""))
    return {"keys_card": may or bool(own) or user.auth_source != "local", "may_own_keys": may, "own_keys": own,
            "rights_of": named,
            "own_key_limit": api_keys.own_limit(db), "new_key": take_new_key(request, db, user, "account"),
            "max_key_name": MAX_API_KEY_NAME, "own_mode_choices": OWN_MODE_CHOICES, "scope_choices": SCOPE_CHOICES,
            "selectable": api_keys.selectable(db, user, "personal") if may else []}


def _page(request: Request, user: User, db: Session, problems: list[Problem] | None = None,
          status_code: int = 200, *, open_form: str | None = None, form: dict[str, Any] | None = None) -> Response:
    return render(request, "my_account.html", {
        "section": "account", "user": user, "problems": problems or [],
        "auth_source_name": AUTH_SOURCE_NAMES.get(user.auth_source, user.auth_source),
        "user_theme": effective_theme(user.theme),
        "user_sidebar": preferences.sidebar_of(db, user) or "default",  # plan 51
        "instance_sidebar": instance_settings.sidebar_default(db),
        "user_motion": preferences.motion_of(db, user) or "default",  # the owner, 7. 12.
        "user_backdrop": preferences.backdrop_of(db, user) or "default",
        "instance_language": i18n.LANGUAGES[instance_settings.instance_language(db)],
        "min_password_length": accounts.MIN_PASSWORD_LENGTH, **_own_keys(request, db, user),
        "other_sessions": web_sessions.count_others(db, user.id, request.state.session_id),
        "open_form": open_form, "form": form or {},
    }, status_code)


# Saving the stored value again (a card saved unchanged) changes nothing: no write, no record.
def _set_language(db: Session, user: User, code: str | None, ip: str) -> None:
    if user.language == code:
        return
    previous, user.language = user.language, code
    audit.record(db, "user.language_changed", actor=user, target_type="user", target_id=user.id,
                 details={"from": previous, "to": code}, ip=ip)


def _set_theme(db: Session, user: User, theme: str | None, ip: str) -> None:
    if user.theme == theme:
        return
    previous, user.theme = user.theme, theme
    audit.record(db, "user.theme_changed", actor=user, target_type="user", target_id=user.id,
                 details={"from": previous, "to": theme}, ip=ip)


def _me(user: User, db: Session) -> dict[str, Any]:
    effective = user.language if user.language in i18n.LANGUAGES else instance_settings.instance_language(db)
    return {"id": user.id, "email": user.email, "name": user.name, "instance_role": user.instance_role,
            "language": user.language, "effective_language": effective,
            "theme": user.theme, "effective_theme": effective_theme(user.theme)}


@router.get("/account")
def my_account(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    return _page(request, user, db)


@router.post("/account/language")
def account_language(request: Request, _csrf: None = Depends(require_csrf), language: str = Form(""),
                     user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    if language and language not in i18n.LANGUAGES:
        return _page(request, user, db, [Problem(UNKNOWN_LANGUAGE, field="language")], 422)
    _set_language(db, user, language or None, client_ip(request))
    db.commit()
    return RedirectResponse("/account?saved=language", status_code=303)


def _save_look(request: Request, user: User, db: Session, field: str, value: str, allowed: tuple[str, ...],
               refused: str, save: Callable[..., None], back: str | None = None) -> Response:
    """One of the account's own looks (`field`: sidebar, motion or backdrop): "default" leaves it to the instance or
    the page, another value not `allowed` is refused; then `back`, else My account with its toast."""
    if value not in (*allowed, "default"):
        return _page(request, user, db, [Problem(refused, field=field)], 422)
    save(db, user, None if value == "default" else value, ip=client_ip(request))
    db.commit()
    return RedirectResponse(back or f"/account?saved={field}", status_code=303)


@router.post("/account/sidebar")
def account_sidebar(request: Request, _csrf: None = Depends(require_csrf), sidebar: str = Form(""),
                    next: str = Form(""), user: User = Depends(require_user),  # noqa: A002
                    db: Session = Depends(get_db)) -> Response:
    """The side panel folded or expanded for this account (plan 51): My account's card (default: as the instance)
    and the panel's own button, which sends the page it was on as `next` and goes back there."""
    return _save_look(request, user, db, "sidebar", sidebar, instance_settings.SIDEBARS, UNKNOWN_SIDEBAR,
                      preferences.set_sidebar, safe_next(next) if next else None)


@router.post("/account/motion")
def account_motion(request: Request, _csrf: None = Depends(require_csrf), motion: str = Form(""),
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """Motion on or off for this account, or as the system asks (the owner, 7. 12.)."""
    return _save_look(request, user, db, "motion", motion, preferences.MOTIONS, UNKNOWN_MOTION,
                      preferences.set_motion)


@router.post("/account/backdrop")
def account_backdrop(request: Request, _csrf: None = Depends(require_csrf), backdrop: str = Form(""),
                     user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """The background lively or calm on every page for this account, or as the page has it (the owner, 7. 12.)."""
    return _save_look(request, user, db, "backdrop", backdrop, preferences.BACKDROPS, UNKNOWN_BACKDROP,
                      preferences.set_backdrop)


@router.post("/account/theme")
def account_theme(request: Request, _csrf: None = Depends(require_csrf), theme: str = Form(""),
                  next: str = Form(""), user: User = Depends(require_user),  # noqa: A002
                  db: Session = Depends(get_db)) -> Response:
    """The theme card of My account and the quick switch at the foot of the menu, which sends
    the page it was on as `next` and goes back there (only to a path on this site)."""
    if theme not in THEMES:
        return _page(request, user, db, [Problem(UNKNOWN_THEME, field="theme")], 422)
    _set_theme(db, user, theme, client_ip(request))
    db.commit()
    return RedirectResponse(safe_next(next) if next else "/account?saved=theme", status_code=303)


@router.post("/account/password")
def account_password(request: Request, _csrf: None = Depends(require_csrf), current_password: str = Form(""),
                     new_password: str = Form(""), end_keys: str = Form(""), user: User = Depends(require_user),
                     db: Session = Depends(get_db)) -> Response:
    if user.auth_source != "local":
        raise HTTPException(403)
    # Guessing the current password (with a stolen session) is limited like sign-in.
    right = accounts.confirm_password(request.app.state.throttle, user, current_password, client_ip(request))
    if right is None:
        return _page(request, user, db, [Problem(TOO_MANY_ATTEMPTS)], 429)
    problems = []
    if not right:
        problems.append(Problem(WRONG_PASSWORD, field="current_password"))
    if problem := accounts.password_problem(new_password):
        problems.append(Problem(problem, field="new_password"))
    if problems:
        return _page(request, user, db, problems, 422)
    user.password_hash = accounts.hash_password(new_password)
    password_links.forget_links(db, user.id)  # an older reset link no longer sets it (review of 3. 12., 3)
    web_sessions.revoke_user_sessions(db, user.id, keep_session_id=request.state.session_id)
    # ticked on the form by default (review of the audit, 8): whoever had the old password may have made a key
    keys = api_keys.revoke_own_keys(db, user.id) if end_keys == "1" else 0
    audit.record(db, "user.password_changed", actor=user, target_type="user", target_id=user.id,
                 details={"api_access_ended": keys} if keys else None, ip=client_ip(request))
    db.commit()
    return RedirectResponse("/account?saved=password", status_code=303)


@router.post("/account/sessions/end-others")
def end_other_sessions(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_user),
                       db: Session = Depends(get_db)) -> Response:
    """Sign out everywhere else (the owner, 13. 12.; the audit of 12. 12.: Sign out ends this browser's session only,
    and a sign-in left on a phone or somebody else's computer ended only with a new password). For every kind of
    account; this browser stays signed in."""
    ended = web_sessions.count_others(db, user.id, request.state.session_id)  # those still good, as the page said
    web_sessions.revoke_user_sessions(db, user.id, keep_session_id=request.state.session_id)
    if ended:
        audit.record(db, "user.sessions_revoked", actor=user, target_type="user", target_id=user.id,
                     details={"sessions_ended": ended}, ip=client_ip(request))
    db.commit()
    return RedirectResponse(f"/account?saved={'other_sessions_ended' if ended else 'nothing_changed'}",
                            status_code=303)


def _rights_of(mode: str, scopes: list[str], projects: list[str], workflows: list[str]
               ) -> tuple[list[str] | None, list[int | str], list[int | str]]:
    """The scopes (None: everything one may) and the selection a form chose (K1)."""
    if mode != "selected":
        return None, [], []
    return list(scopes), chosen_ids(projects), chosen_ids(workflows)


@router.post("/account/api-keys")
def create_own_key(request: Request, _csrf: None = Depends(require_csrf), key_name: str = Form(""),
                   mode: str = Form("all"), scopes: list[str] = Form([]), projects: list[str] = Form([]),
                   workflows: list[str] = Form([]), key_password: str = Form(""),
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """A key of one's own (Forbidden when the account may not have keys); shown once after the redirect. Made only
    with the account's current password (audit of 5. 12., I1): a stolen session makes no key that outlives it."""
    user_id = user.id
    chosen_scopes, project_ids, workflow_ids = _rights_of(mode, scopes, projects, workflows)
    typed = {"key_name": key_name, "mode": mode, "scopes": scopes, "projects": chosen_ids(projects),
             "workflows": chosen_ids(workflows)}
    if user.auth_source == "local":  # any other account may have no key of its own: Forbidden below
        right = accounts.confirm_password(request.app.state.throttle, user, key_password, client_ip(request))
        if right is None:
            return _page(request, user, db, [Problem(TOO_MANY_ATTEMPTS)], 429)
        if not right:
            return _page(request, user, db, [Problem(WRONG_PASSWORD, field="key_password")], 422,
                         open_form="new-key", form=typed)
    try:
        _key, token = api_keys.create_personal(db, user, name=key_name, scopes=chosen_scopes, project_ids=project_ids,
                                               workflow_ids=workflow_ids, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        problems = problems_of(refused, {"name": "key_name"})
        return _page(request, user, db, problems, 422, open_form=opened_dialog("new-key", problems),
                     form={"key_name": key_name, "mode": mode, "scopes": scopes, "projects": project_ids,
                           "workflows": workflow_ids})
    db.commit()
    return RedirectResponse(f"/account?key={hold_secret(token, owner_id=user_id, place='account')}", status_code=303)


@router.post("/account/api-keys/{key_id}/rights")
def own_key_rights(request: Request, key_id: int, _csrf: None = Depends(require_csrf), mode: str = Form("all"),
                   scopes: list[str] = Form([]), projects: list[str] = Form([]), workflows: list[str] = Form([]),
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    """What a key of one's own reads (K7); only its owner changes it (Forbidden otherwise)."""
    chosen_scopes, project_ids, workflow_ids = _rights_of(mode, scopes, projects, workflows)
    own = api_keys.get_own(db, user, key_id)
    before = (own.scopes, own.limited, key_selection.chosen(db, key_id))
    try:
        after = api_keys.set_rights(db, user, key_id, scopes=chosen_scopes, project_ids=project_ids,
                                    workflow_ids=workflow_ids, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        fields = {name: f"{name}-{key_id}" for name in ("scopes", "projects", "workflows")}
        problems = problems_of(refused, fields)
        return _page(request, user, db, problems, 422, open_form=opened_dialog(f"own-key-{key_id}-rights", problems),
                     form={"key_id": key_id, "mode": mode, "scopes": scopes, "projects": project_ids,
                           "workflows": workflow_ids})
    db.commit()
    unchanged = before == (after.scopes, after.limited, key_selection.chosen(db, key_id))
    return RedirectResponse(f"/account?saved={'nothing_changed' if unchanged else 'own_key_rights_saved'}",
                            status_code=303)


@router.post("/account/api-keys/{key_id}/revoke")
def revoke_own_key(request: Request, key_id: int, _csrf: None = Depends(require_csrf),
                   user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    api_keys.revoke(db, user, key_id, own=True, ip=client_ip(request))
    db.commit()
    return RedirectResponse("/account?saved=own_key_revoked", status_code=303)


class LanguageChoice(BaseModel):
    language: str | None


class ThemeChoice(BaseModel):
    theme: str | None  # None: the default, dark


@router.get("/api/v1/me")
def api_me(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _me(user, db)


@router.put("/api/v1/me/language")
def api_me_language(request: Request, choice: LanguageChoice, user: User = Depends(require_user),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    if choice.language is not None and choice.language not in i18n.LANGUAGES:
        raise HTTPException(422)
    _set_language(db, user, choice.language, client_ip(request))
    db.commit()
    return _me(user, db)


@router.put("/api/v1/me/theme")
def api_me_theme(request: Request, choice: ThemeChoice, user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    if choice.theme is not None and choice.theme not in THEMES:
        raise HTTPException(422)
    _set_theme(db, user, choice.theme, client_ip(request))
    db.commit()
    return _me(user, db)
