# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → API (design of users and API keys, section 5, R7, R8, R10, R12, R13): the cards Keys,
Keys of their own and How to use the API. The usage of the keys is Settings → Log → API log
(web/settings/log.py), where the item Usage of a key's menu leads.

- Keys: every key, service and personal, the newest first, with its kind and rights ("Service:
  everything", "Service: workflows, runs", "Own: Jana"), its preview, state, when it was made and
  last used, and the menu of the row: Usage (the log of the key), Rights (service keys), Disable or
  Enable, Revoke. An admin may not change the key of an owner (R1): its row has Usage only. As in
  Settings → Users, the page draws the dialogs Rights and Revoke of one key only, the one its
  address names (?key_id=<id>, or the key of a refused form): the menu's items link there, and the
  menus are built by app.js from the rows' actions (row_menu_light). "Create
  service key" opens a dialog with the name and what the key reads: everything (read), or only the
  ticked read areas (keys only read, R11). The new key is shown once: the form redirects with
  ?key=<handle> and the page takes the key from the server's memory (web/secrets.py).
- Keys of their own: the most active keys of their own per account (0: no limit).
- How to use the API: a request with curl and the description of the API (/api/v1/openapi.json).
The routes call flowyard.api_keys and flowyard.instance_settings; every form comes back to the
section with a toast."""
# Adapted from Jellyscope (jellyscope/templates/settings/api.html and web/settings/accounts.py, same
# author): the cards and the table of keys, the root key with "everything" or "only selected", the limit
# of one's own keys and the card on how to use it.
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import api_keys, i18n, instance_settings, key_selection
from ...i18n_keys import N_
from ...models import ALL_SCOPES, MAX_API_KEY_NAME, ApiKey, User
from ...projects import Invalid
from ...roles import Forbidden
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, opened_dialog, problems_of
from ..overview import number, relative_time
from ..secrets import hold_secret, take_new_key
from ..key_texts import SCOPE_CHOICES, SCOPE_NAMES, chosen_ids, selection_text
from . import page

router = APIRouter()

NEVER_USED = N_("never#used")
EVERYTHING = N_("everything#what a key reads")
SERVICE_KIND = N_("Service: {scopes}")
OWN_KIND = N_("Own: {name}")
WHOLE_NUMBER = N_("Enter a whole number from {low} to {high}.")
# The short names of the read areas in the list of keys; MODE_CHOICES and SCOPE_CHOICES are the
# cards of the dialogs.
MODE_CHOICES = (("all", N_("Everything (read)"), N_("Reads every area, also those a later version adds.")),
                ("selected", N_("Only selected"),
                 N_("Only the areas ticked below. An area a later version adds stays off.")))


# --- what the section shows ----------------------------------------------------------------------

def _kind(row: api_keys.KeyRow, counts: tuple[int, int] | None = None, limited: bool = False) -> str:
    if row.kind == "personal":
        text = i18n.translate_with(OWN_KIND, None, name=row.owner_name or "")
    elif tuple(row.scopes or ()) == (ALL_SCOPES,):
        text = i18n.translate_with(SERVICE_KIND, None, scopes=i18n.translate(EVERYTHING))
    else:
        names = ", ".join(i18n.translate(SCOPE_NAMES[scope]) for scope in row.scopes or () if scope in SCOPE_NAMES)
        text = i18n.translate_with(SERVICE_KIND, None, scopes=names)
    return text + (selection_text(counts or (0, 0)) if limited else "")


def _key_view(db: Session, actor: User, row: api_keys.KeyRow, counts: dict[int, tuple[int, int]] | None = None,
              limited: set[int] | None = None) -> dict[str, Any]:
    owner = db.get(User, row.owner_id) if row.owner_id is not None else None
    state = "disabled" if row.disabled else "active"
    if owner is not None and not api_keys.may_own_keys(db, owner):
        state = "not_allowed"  # R13: it stopped working and stays in the list
    # R1: an admin leaves the personal keys of the owners alone (his own aside).
    may_change = True  # every admin changes every key (W1)
    key = f"key-{row.id}"
    menu: list[dict[str, Any]] = [{"href": f"/settings?section=log&log_kind=api&log_key={row.id}#api-log",
                                   "label": i18n.translate(N_("Usage"))}]
    if may_change:
        if row.kind == "service":
            menu.append({"href": _dialog_address(row.id, "rights"), "label": i18n.translate(N_("Rights…"))})
        menu.append({"form": f"{key}-enable" if row.disabled else f"{key}-disable",
                     "label": i18n.translate(N_("Enable") if row.disabled else N_("Disable"))})
        menu += [{"line": True}, {"href": _dialog_address(row.id, "revoke"), "label": i18n.translate(N_("Revoke…")),
                                  "danger": True}]
    scopes = list(row.scopes or ())
    return {"row": row, "kind_text": _kind(row, (counts or {}).get(row.id), row.id in (limited or set())),
            "state": state, "may_change": may_change, "menu": menu,
            "mode": "all" if scopes == [ALL_SCOPES] else "selected",
            "scopes": [] if scopes == [ALL_SCOPES] else scopes,
            "created": relative_time(row.created_at),
            "last_used": relative_time(row.last_used_at) if row.last_used_at else i18n.translate(NEVER_USED)}


def _dialog_address(key_id: int, action: str) -> str:
    """The address that draws the key's dialogs and opens the one of `action`."""
    return f"/settings?section=api&key_id={key_id}#key-{key_id}-{action}"


def _named(request: Request) -> int | None:
    """The key whose dialogs the page draws: ?key_id=<id>, or the <id> of the form posted to
    /settings/api/keys/<id>/<action> that came back refused."""
    return number(request.query_params.get("key_id") or str(request.path_params.get("key_id") or ""))


@page.section("api")
def api_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    rows = api_keys.list_all(db, user)
    limited = {row.id for row in rows if row.limited}
    counts = key_selection.counts(db, sorted(limited))
    keys = [_key_view(db, user, row, counts, limited) for row in rows]
    named = _named(request)
    chosen = next((view for view in keys if view["row"].id == named and view["may_change"]), None)
    if chosen is not None:
        chosen["projects"], chosen["workflows"] = key_selection.chosen(db, chosen["row"].id)
        stored = db.get(ApiKey, chosen["row"].id)
        chosen["hidden"] = key_selection.hidden(db, user, stored) if stored is not None and stored.limited else 0
    origin = request.app.state.settings.public_origin or f"{request.url.scheme}://{request.url.netloc}"
    return {"keys": keys, "chosen": chosen, "new_key": take_new_key(request, db, user, "settings"),
            "mode_choices": MODE_CHOICES, "scope_choices": SCOPE_CHOICES, "max_key_name": MAX_API_KEY_NAME,
            "selectable": api_keys.selectable(db, user, "service"),
            "own_key_limit": instance_settings.api_own_key_limit(db),
            "limit_range": instance_settings.API_OWN_KEY_LIMIT_RANGE, "api_origin": origin}


# --- the forms -------------------------------------------------------------------------------------

def _back(code: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?section=api&saved={code}", status_code=303)


def _refused(request: Request, db: Session, user: User, problems: list[Problem], dialog: str | None = None,
             form: dict[str, Any] | None = None) -> Response:
    db.rollback()
    return page.settings_page(request, db, user, "api", problems=problems, status_code=422, form=form,
                              open_form=opened_dialog(dialog, problems))


def _chosen(mode: str, scopes: list[str]) -> list[str]:
    """What the dialog chose: everything, else the ticked areas (keys only read)."""
    return [ALL_SCOPES] if mode == "all" else list(scopes)


@router.post("/settings/api/keys")
def create_key(request: Request, _csrf: None = Depends(require_csrf), key_name: str = Form(""),
               mode: str = Form("all"), scopes: list[str] = Form([]), projects: list[str] = Form([]),
               workflows: list[str] = Form([]), user: User = Depends(require_instance_admin),
               db: Session = Depends(get_db)) -> Response:
    user_id = user.id
    # "Everything" reads everything: a selection sent along with it is no selection (K1).
    project_ids, workflow_ids = (chosen_ids(projects), chosen_ids(workflows)) if mode == "selected" else ([], [])
    try:
        _key, token = api_keys.create_service(db, user, name=key_name, scopes=_chosen(mode, scopes),
                                              project_ids=project_ids, workflow_ids=workflow_ids,
                                              ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, problems_of(refused, {"name": "key_name"}), "new-key",
                        {"key_name": key_name, "mode": mode, "scopes": scopes, "projects": project_ids,
                         "workflows": workflow_ids})
    db.commit()
    # Only now that it exists: the address carries the handle, never the key.
    return RedirectResponse(f"/settings?section=api&key={hold_secret(token, owner_id=user_id, place='settings')}",
                            status_code=303)


@router.post("/settings/api/keys/{key_id}/rights")
def key_rights(request: Request, key_id: int, _csrf: None = Depends(require_csrf), mode: str = Form("selected"),
               scopes: list[str] = Form([]), projects: list[str] = Form([]), workflows: list[str] = Form([]),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    before = api_keys.get(db, user, key_id)
    if before.kind != "service":  # a key of one's own: only its owner changes it, in My account
        raise Forbidden(api_keys.KEY_OF_ANOTHER)
    project_ids, workflow_ids = (chosen_ids(projects), chosen_ids(workflows)) if mode == "selected" else ([], [])
    selection_before = key_selection.chosen(db, key_id)
    try:
        after = api_keys.set_rights(db, user, key_id, scopes=_chosen(mode, scopes), project_ids=project_ids,
                                    workflow_ids=workflow_ids, ip=client_ip(request))
    except Invalid as refused:
        fields = {name: f"{name}-{key_id}" for name in ("scopes", "projects", "workflows")}
        return _refused(request, db, user, problems_of(refused, fields), f"key-{key_id}-rights",
                        {"key_id": key_id, "mode": mode, "scopes": scopes, "projects": project_ids,
                         "workflows": workflow_ids})
    db.commit()
    unchanged = (before.scopes, before.limited, selection_before) == (after.scopes, after.limited,
                                                                       key_selection.chosen(db, key_id))
    return _back(NOTHING_CHANGED if unchanged else "api_key_rights_saved")


def _switch(request: Request, db: Session, user: User, key_id: int, disabled: bool) -> Response:
    before = api_keys.get(db, user, key_id)
    change = api_keys.disable if disabled else api_keys.enable
    after = change(db, user, key_id, ip=client_ip(request))
    db.commit()
    if before.disabled == after.disabled:
        return _back(NOTHING_CHANGED)
    return _back("api_key_disabled" if disabled else "api_key_enabled")


@router.post("/settings/api/keys/{key_id}/disable")
def disable_key(request: Request, key_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    return _switch(request, db, user, key_id, True)


@router.post("/settings/api/keys/{key_id}/enable")
def enable_key(request: Request, key_id: int, _csrf: None = Depends(require_csrf),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    return _switch(request, db, user, key_id, False)


@router.post("/settings/api/keys/{key_id}/revoke")
def revoke_key(request: Request, key_id: int, _csrf: None = Depends(require_csrf),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    api_keys.revoke(db, user, key_id, ip=client_ip(request))
    db.commit()
    return _back("api_key_revoked")


def _save_count(request: Request, db: Session, user: User, field: str, text: str, allowed: tuple[int, int],
                setter: Any, code: str) -> Response:
    value = page.whole_number(text, allowed)
    if value is None:
        problem = Problem(WHOLE_NUMBER, field=field, values={"low": allowed[0], "high": allowed[1]})
        return _refused(request, db, user, [problem], form={field: text})
    changed = setter(db, value, actor=user, ip=client_ip(request))
    db.commit()
    return _back(code if changed else NOTHING_CHANGED)


@router.post("/settings/api/limit")
def save_limit(request: Request, _csrf: None = Depends(require_csrf), own_key_limit: str = Form(""),
               user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    return _save_count(request, db, user, "own_key_limit", own_key_limit, instance_settings.API_OWN_KEY_LIMIT_RANGE,
                       instance_settings.set_api_own_key_limit, "api_limit_saved")
