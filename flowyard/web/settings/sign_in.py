# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Sign-in (design of sign-in through LDAP and OpenID Connect, section 5, S1, S2, S11,
S12, S16; plan 05, Task 6): the cards Local sign-in, LDAP and SSO, for the admins of the instance
(since plan 08 every admin, Ruling R22 of plan 05). The rules are flowyard.auth.settings'; the
routes only turn the forms into its changes.

- Each way is turned on and off by a button of its own; turning one off asks first and says how many
  sessions end (S16).
- The LDAP form leaves the stored bind password alone when its field is empty; flowyard.auth.settings
  asks for it again when the server, the security or the bind DN changes (S11). Mappings are lines
  "<value> → <group of Flowyard or admin>" (-> works too).
- Test connection asks the directory as saved about a name and shows what it says; it saves nothing
  and signs nobody in (Ruling R23: the saved settings, so save before testing).
- A provider's dialog shows the address it sends people back to (FLOWYARD_PUBLIC_URL); without that
  address the card says SSO needs it. Secrets are never sent back to the page."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import i18n, instance_settings
from ...auth import ldap, oidc_check
from ...auth import settings as sign_in
from ...i18n_keys import N_
from ...models import Group, User
from ...projects import FieldProblem, Invalid
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, opened_dialog, problems_of
from . import page

router = APIRouter()

ARROWS = ("→", "->")
MAPPING_FORM = N_("Write a mapping on each line: the value, an arrow (→ or ->) and a group of Flowyard or admin.")
NO_SUCH_GROUP = N_("There is no group “{name}”.")
ADMIN_UNCLEAR = N_("A group of Flowyard is called “{name}” too, so → admin is not clear: rename that group.")
PROVIDER_FORM_FIELDS = ("name", "issuer", "internal_url", "client_id", "client_secret", "scopes", "groups_claim",
                        "allowed_domains", "required_groups", "mappings", "trust_email_without_verified")
LDAP_FIELDS = ("server_url", "security", "verify_certificate", "bind_dn", "base_dn", "user_filter", "email_attribute",
               "name_attribute", "group_base_dn", "group_filter", "required_group")
PROVIDER_TEXTS = ("name", "issuer", "client_id", "scopes", "groups_claim")
# a check of Test the connection on the page: its data-ok and its mark (None: it could not be told)
TEST_RESULTS = {True: ("true", "✓"), False: ("false", "✗"), None: ("unknown", "?")}


def _groups(db: Session) -> dict[int, str]:
    return dict(db.execute(select(Group.id, Group.name)).all())


def _lines(rows: list[dict[str, Any]], key: str, groups: dict[int, str]) -> str:
    return "\n".join(f"{row[key]} → {'admin' if row.get('role') == 'admin' else groups.get(row.get('group_id'), '?')}"
                     for row in rows)


def _mappings(db: Session, text: str, key: str) -> list[dict[str, Any]]:
    """The rows of a mappings textarea; Invalid (field mappings) for a line it cannot read."""
    groups = _groups(db)
    names = {name.casefold(): group_id for group_id, name in groups.items()}
    rows: list[dict[str, Any]] = []
    for line in (line.strip() for line in text.splitlines()):
        if not line:
            continue
        arrow = next((arrow for arrow in ARROWS if arrow in line), None)
        value, target = (part.strip() for part in line.rsplit(arrow, 1)) if arrow else ("", "")
        if not value or not target:
            raise Invalid([FieldProblem("mappings", MAPPING_FORM)])
        if target.casefold() == "admin":
            if "admin" in names:  # "→ Admin" might mean that group (review of plan 05, I3)
                raise Invalid([FieldProblem("mappings", ADMIN_UNCLEAR, {"name": groups[names["admin"]]})])
            rows.append({key: value, "role": "admin"})
        elif target.casefold() in names:
            rows.append({key: value, "group_id": names[target.casefold()]})
        else:
            raise Invalid([FieldProblem("mappings", NO_SUCH_GROUP, {"name": target})])
    return rows


def _list(text: str) -> list[str]:
    return [line.strip() for line in text.replace(",", "\n").splitlines() if line.strip()]


def _callback(origin: str | None, provider_id: int) -> str | None:
    """The address a provider sends people back to (its redirect URI); None without FLOWYARD_PUBLIC_URL."""
    return f"{origin}/auth/oidc/{provider_id}/callback" if origin else None


def _test_shown(test: dict[str, Any] | None) -> dict[str, Any] | None:
    """A provider's test for the page: each check's result (TEST_RESULTS) and its words in the reader's language."""
    if test is None:
        return None
    checks = []
    for one in test["checks"]:
        ok, mark = TEST_RESULTS[one.ok]
        checks.append({"key": one.key, "ok": ok, "mark": mark,
                       "text": i18n.translate_with(one.message, None, **one.values)})
    return {**test, "checks": checks}


@page.section("sign-in")
def sign_in_context(request: Request, db: Session, _user: User) -> dict[str, Any]:
    app_settings = request.app.state.settings
    shown, groups = sign_in.public_settings(db), _groups(db)
    origin = app_settings.public_origin
    return {"sign_in": {
        "local_enabled": shown["local_enabled"], "local_sessions": sign_in.sessions_to_end(db, local=True),
        # local sign-in alone is not offered to be turned off (the owner, 8. 12.)
        "local_only": not shown["ldap"]["enabled"] and not any(one["enabled"] for one in shown["providers"]),
        "ldap": shown["ldap"], "ldap_mappings": _lines(shown["ldap"]["mappings"], "group", groups),
        "ldap_sessions": sign_in.sessions_to_end(db, ldap=True), "demo": app_settings.ldap_demo_file is not None,
        "test": getattr(request.state, "ldap_test", None), "public_origin": origin,
        "provider_test": _test_shown(getattr(request.state, "provider_test", None)),
        "providers": [{**provider, "mappings_text": _lines(provider["mappings"], "claim", groups),
                       "allowed_domains_text": "\n".join(provider["allowed_domains"]),
                       "required_groups_text": "\n".join(provider["required_groups"]),
                       "callback": _callback(origin, provider["id"]),
                       "sessions": sign_in.sessions_to_end(db, provider_id=provider["id"])}
                      for provider in shown["providers"]],
        "group_names": sorted(groups.values(), key=str.casefold)}}


def _back(code: str, anchor: str) -> Response:
    return RedirectResponse(f"/settings?section=sign-in&saved={code}#{anchor}", status_code=303)


def _local_off(db: Session) -> bool:
    return not instance_settings.local_sign_in_enabled(db)


def _said(code: str, local_was_off: bool, db: Session) -> str:
    """The saved message; its "_local_on" form when the change turned local sign-in on (auth.settings._keep_a_way)."""
    turned_on = local_was_off and instance_settings.local_sign_in_enabled(db)
    return f"{code}_local_on" if turned_on else code


def _refused(request: Request, db: Session, user: User, refused: Invalid, dialog: str | None,
             form: dict[str, Any], fields: dict[str, str] | None = None) -> Response:
    db.rollback()
    problems = problems_of(refused, fields)
    return page.settings_page(request, db, user, "sign-in", problems=problems, status_code=422, form=form,
                              open_form=opened_dialog(dialog, problems))


@router.post("/settings/sign-in/local")
def set_local(request: Request, _csrf: None = Depends(require_csrf), enabled: str = Form(""),
              user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        changed = sign_in.set_local_enabled(db, user, enabled == "1", ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, None, {})
    db.commit()
    return _back("sign_in_saved" if changed else NOTHING_CHANGED, "local-sign-in")


def _ldap_changes(db: Session, form: dict[str, str]) -> dict[str, Any]:
    changes: dict[str, Any] = {field: form.get(field, "") for field in LDAP_FIELDS}
    changes["verify_certificate"] = form.get("verify_certificate") == "1"
    changes["mappings"] = _mappings(db, form.get("mappings", ""), "group")
    changes["bind_password"] = form.get("bind_password", "")
    changes["forget_bind_password"] = form.get("forget_bind_password") == "1"
    return changes


@router.post("/settings/sign-in/ldap")
async def save_ldap(request: Request, _csrf: None = Depends(require_csrf), user: User = Depends(require_instance_admin),
                    db: Session = Depends(get_db)) -> Response:
    form = {key: str(value) for key, value in (await request.form()).items() if key != "csrf_token"}
    shown = {key: value for key, value in form.items() if key != "bind_password"}  # never back to the page
    try:
        before, local_was_off = sign_in.load_ldap(db), _local_off(db)
        after = sign_in.save_ldap(db, user, _ldap_changes(db, form), box=request.app.state.secret_box,
                                  ip=client_ip(request), demo=request.app.state.settings.ldap_demo_file is not None)
    except Invalid as refused:
        return _refused(request, db, user, refused, None, {"card": "ldap", **shown})
    db.commit()
    return _back(_said("sign_in_saved" if after != before else NOTHING_CHANGED, local_was_off, db), "ldap")


@router.post("/settings/sign-in/ldap/enabled")
def set_ldap(request: Request, _csrf: None = Depends(require_csrf), enabled: str = Form(""),
             user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        before, local_was_off = sign_in.load_ldap(db), _local_off(db)
        after = sign_in.save_ldap(db, user, {"enabled": enabled == "1"}, box=request.app.state.secret_box,
                                  ip=client_ip(request), demo=request.app.state.settings.ldap_demo_file is not None)
    except Invalid as refused:
        return _refused(request, db, user, refused, None, {})
    db.commit()
    return _back(_said("sign_in_saved" if after != before else NOTHING_CHANGED, local_was_off, db), "ldap")


@router.post("/settings/sign-in/ldap/test")
def test_ldap(request: Request, _csrf: None = Depends(require_csrf), username: str = Form(""),
              user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    directory = ldap.directory_for(db, request.app.state.settings, request.app.state.secret_box)
    request.state.ldap_test = {"username": username,
                               "report": ldap.test_connection(db, user, username[:256], directory=directory)}
    return page.settings_page(request, db, user, "sign-in", form={"card": "ldap-test", "username": username})


def _provider_changes(db: Session, form: dict[str, str]) -> dict[str, Any]:
    changes: dict[str, Any] = {field: form.get(field, "") for field in PROVIDER_TEXTS}
    changes["allowed_domains"] = _list(form.get("allowed_domains", ""))
    changes["required_groups"] = _list(form.get("required_groups", ""))
    changes["mappings"] = _mappings(db, form.get("mappings", ""), "claim")
    changes["trust_email_without_verified"] = form.get("trust_email_without_verified") == "1"
    # unticked, the internal address goes (the owner, 3. 12.: a box to tick, then its address)
    changes["internal_url"] = form.get("internal_url", "") if form.get("use_internal") == "1" else ""
    changes["client_secret"] = form.get("client_secret", "")
    return changes


async def _provider_form(request: Request) -> tuple[dict[str, str], dict[str, Any]]:
    """The provider's form as sent, and what goes back to the page when it is refused (never the secret)."""
    form = {key: str(value) for key, value in (await request.form()).items() if key != "csrf_token"}
    shown: dict[str, Any] = {key: value for key, value in form.items() if key != "client_secret"}
    shown.update({f"{field}_text": form.get(field, "") for field in ("allowed_domains", "required_groups", "mappings")})
    shown["trust_email_without_verified"] = form.get("trust_email_without_verified") == "1"
    return form, shown


def _provider_dialog(provider_id: int | None) -> str:
    return "new-provider" if provider_id is None else f"provider-{provider_id}-edit"


def _provider_refused(request: Request, db: Session, user: User, refused: Invalid, provider_id: int | None,
                      shown: dict[str, Any]) -> Response:
    """A provider's form refused: the problems at the fields of its dialog alone (review M3)."""
    suffix = "-new" if provider_id is None else f"-{provider_id}"
    return _refused(request, db, user, refused, _provider_dialog(provider_id), {"provider_id": provider_id, **shown},
                    {field: field + suffix for field in PROVIDER_FORM_FIELDS})


async def _save_provider(request: Request, db: Session, user: User, provider_id: int | None) -> Response:
    form, shown = await _provider_form(request)
    # off the event loop: with only an internal address a save asks the provider for its issuer (review of plan 68)
    return await run_in_threadpool(_saved_provider, request, db, user, provider_id, form, shown)


def _saved_provider(request: Request, db: Session, user: User, provider_id: int | None, form: dict[str, str],
                    shown: dict[str, Any]) -> Response:
    try:
        saved = sign_in.save_provider(db, user, provider_id, _provider_changes(db, form),
                                      box=request.app.state.secret_box,
                                      public_origin=request.app.state.settings.public_origin, ip=client_ip(request))
    except Invalid as refused:
        return _provider_refused(request, db, user, refused, provider_id, shown)
    db.commit()
    return _back("provider_saved", f"provider-{saved.id}-edit" if provider_id is None else f"provider-{saved.id}")


@router.post("/settings/sign-in/providers")
async def create_provider(request: Request, _csrf: None = Depends(require_csrf),
                          user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    return await _save_provider(request, db, user, None)


async def _test_provider(request: Request, db: Session, user: User, provider_id: int | None) -> Response:
    """Test the connection (plan 68; the owner, 8. 12.): the form's values checked against the provider; when the
    discovery, the issuer, the keys and the client pass, the provider is saved (a new one turned off) and its dialog
    opens again with its redirect address and the results. Else nothing is saved and the dialog shows what failed.
    The provider is asked off the event loop: one that does not answer must not hold the server (review of plan 68)."""
    form, shown = await _provider_form(request)
    return await run_in_threadpool(_tested_provider, request, db, user, provider_id, form, shown)


def _tested_provider(request: Request, db: Session, user: User, provider_id: int | None, form: dict[str, str],
                     shown: dict[str, Any]) -> Response:
    app = request.app.state
    origin = app.settings.public_origin
    try:  # the mappings too: a line they cannot read is said at its field, as a save says it
        changes = _provider_changes(db, form)
        tried, secret = sign_in.provider_for_test(db, user, provider_id, changes, box=app.secret_box,
                                                  public_origin=origin)
    except Invalid as refused:  # as a save: nothing is sent (a new issuer without its secret, review focus 2)
        return _provider_refused(request, db, user, refused, provider_id, shown)
    # a new provider has no redirect address yet: its check waits for the next test
    callback = None if provider_id is None else _callback(origin, provider_id)
    checks = oidc_check.check_connection(tried, secret, callback)
    if not oidc_check.passed(checks):
        db.rollback()
        dialog = _provider_dialog(provider_id)
        request.state.provider_test = {"dialog": dialog, "checks": checks, "saved": False}
        shown["issuer"] = tried.issuer  # found at the internal address, it shows in the form
        return page.settings_page(request, db, user, "sign-in", status_code=422, open_form=dialog,
                                  form={"provider_id": provider_id, **shown})
    try:  # another request may have taken the issuer meanwhile
        saved = sign_in.save_provider(db, user, provider_id, {**changes, "issuer": tried.issuer}, box=app.secret_box,
                                      public_origin=origin, ip=client_ip(request))
    except Invalid as refused:
        return _provider_refused(request, db, user, refused, provider_id, shown)
    db.commit()
    opened = _provider_dialog(saved.id)
    request.state.provider_test = {"dialog": opened, "checks": checks, "saved": True, "new": provider_id is None}
    return page.settings_page(request, db, user, "sign-in", open_form=opened)


@router.post("/settings/sign-in/providers/test")  # before /providers/{provider_id}, which "test" would match
async def test_new_provider(request: Request, _csrf: None = Depends(require_csrf),
                            user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    return await _test_provider(request, db, user, None)


@router.post("/settings/sign-in/providers/{provider_id}/test")
async def test_provider(request: Request, provider_id: int, _csrf: None = Depends(require_csrf),
                        user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    sign_in.get_provider(db, provider_id)  # 404 for one that does not exist
    return await _test_provider(request, db, user, provider_id)


@router.post("/settings/sign-in/providers/{provider_id}")
async def edit_provider(request: Request, provider_id: int, _csrf: None = Depends(require_csrf),
                        user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    sign_in.get_provider(db, provider_id)  # 404 for one that does not exist
    return await _save_provider(request, db, user, provider_id)


@router.post("/settings/sign-in/providers/{provider_id}/enabled")
def set_provider(request: Request, provider_id: int, _csrf: None = Depends(require_csrf), enabled: str = Form(""),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        before, local_was_off = sign_in.get_provider(db, provider_id).enabled, _local_off(db)
        sign_in.save_provider(db, user, provider_id, {"enabled": enabled == "1"}, box=request.app.state.secret_box,
                              public_origin=request.app.state.settings.public_origin, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, None, {})
    db.commit()
    return _back(_said("sign_in_saved" if before != (enabled == "1") else NOTHING_CHANGED, local_was_off, db),
                 f"provider-{provider_id}")


@router.post("/settings/sign-in/providers/{provider_id}/delete")
def delete_provider(request: Request, provider_id: int, _csrf: None = Depends(require_csrf),
                    user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    local_was_off = _local_off(db)
    sign_in.delete_provider(db, user, provider_id, ip=client_ip(request))
    db.commit()
    return _back(_said("provider_deleted", local_was_off, db), "sso")
