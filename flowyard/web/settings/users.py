# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Users: every account with its role, source, state and last sign-in, and what an admin
of the instance does to it (design of users and API keys, section 5). The routes only call
flowyard.users_admin, which decides who may do what (R1-R3, R14); the page offers only what it
allows (users_admin.actions), and a request for anything else gets its refusal: 403 with "You
can't change this account.", or the problem at its field.

Each account has its dialogs (Change role, API keys of their own, New password, Disable, Delete),
but the page draws those of one account only, the one its address names: the items of a row's
menu are links to /settings?section=users&user=<id>#user-<id>-<action>, which open the dialog (app.js,
or noscript.css as a card without JavaScript), and a refused form of /settings/users/<id>/<action>
comes back with that account's dialogs. So the page stays small with hundreds of accounts, and
only that account's projects are looked up. Enable is a plain form. Disable and Delete name the
team projects the account is the only owner of, which are left without an owner (P1, P2: nobody
takes them over; an admin manages them). Every form comes back to the section with a toast
(?saved=), "Nothing changed." for a change to the same; one who changes their own role is signed
out with it (R3) and goes to the sign-in page."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from ... import accounts, authors, i18n, mail, password_links, users_admin
from ...auth import external
from ...auth import settings as sign_in_settings
from ...i18n_keys import N_
from ...models import INSTANCE_ROLES, DirectoryGone, User
from ...projects import FieldProblem, Invalid
from ..base import client_ip, get_db, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, opened_dialog, problems_of
from ..my_account import AUTH_SOURCE_NAMES
from ..overview import number, relative_time
from . import page

router = APIRouter()

NEVER = N_("never#signed in")
ROLE_DESCRIPTIONS = {"admin": N_("Manages everything: the settings, users, groups, API keys, updates and every project, the other admins too."),
                     "member": N_("Works in the projects they are a member of.")}
# The exception for API keys of their own (users.api_keys_override; "groups": none, NULL).
OVERRIDE_CHOICES = (("groups", N_("As the groups say"), N_("Allowed when one of their groups allows it.")),
                    ("allow", N_("Allow"), N_("Always, whatever the groups say.")),
                    ("deny", N_("Deny"), N_("Never, whatever the groups say.")))
# Each action of a row: its dialog (#user-<id>-<action>) and the field of Actions that allows it.
_ALLOWED_BY = {"role": "roles", "api-keys": "api_keys_override", "password": "password", "disable": "disable",
               "delete": "delete"}


def dialog_address(user_id: int, action: str) -> str:
    """The address that draws the account's dialogs and opens the one of `action`."""
    return f"/settings?section=users&user={user_id}#user-{user_id}-{action}"


def _menu(person: users_admin.UserRow, allowed: users_admin.Actions, mail_on: bool = False) -> list[dict[str, Any]]:
    """The items of the row's menu, in the reader's language: links to the account's dialogs."""
    items: list[dict[str, Any]] = []
    if allowed.invite and mail_on:  # an account without a password yet (3. 12.)
        items.append({"form": f"user-{person.id}-invite", "label": i18n.translate(N_("Send the invitation again"))})
    if allowed.roles:
        items.append({"href": dialog_address(person.id, "role"), "label": i18n.translate(N_("Change role…"))})
    if allowed.api_keys_override:
        items.append({"href": dialog_address(person.id, "api-keys"),
                      "label": i18n.translate(N_("API keys of their own…"))})
    if allowed.password:
        items.append({"href": dialog_address(person.id, "password"),
                      "label": i18n.translate(N_("Set a new password…"))})
    if allowed.enable:
        items.append({"form": f"user-{person.id}-enable", "label": i18n.translate(N_("Enable"))})
    dangerous = [{"href": dialog_address(person.id, action), "label": i18n.translate(label), "danger": True}
                 for action, label in (("disable", N_("Disable…")), ("delete", N_("Delete…")))
                 if getattr(allowed, action)]
    return items + ([{"line": True}] if items and dangerous else []) + dangerous


def _sources(db: Session, rows: list[users_admin.UserRow]) -> tuple[set[int], dict[int, str]]:
    """(the accounts whose source decides their role, S14; the provider's name of each SSO account)."""
    ids = [row.id for row in rows if row.auth_source != "local"]
    found = list(db.scalars(select(User).where(User.id.in_(ids)))) if ids else []
    known = sign_in_settings.providers(db)  # once, not once per account (review of plan 05, M10)
    by_id, by_issuer = {p.id: p.name for p in known}, {p.issuer: p.name for p in known}
    providers = {}
    for user in found:  # as external.provider_of: the issuer of its external id, or the one it waits for
        if user.auth_source != "oidc":
            continue
        if user.external_id is not None:
            name = by_issuer.get(user.external_id.split("|", 1)[0])
        else:
            name = by_id.get(user.link_provider_id)
        if name is not None:
            providers[user.id] = name
    return external.accounts_with_managed_roles(db, found), providers


def _person(actor: User, row: users_admin.UserRow, allowed: users_admin.Actions,
            sources: tuple[set[int], dict[int, str]] = (set(), {}), mail_on: bool = False,
            gone: frozenset[int] = frozenset()) -> dict[str, Any]:
    managed, providers = sources
    source = i18n.translate_with(N_("SSO: {name}"), name=providers[row.id]) if row.id in providers else \
        i18n.translate(AUTH_SOURCE_NAMES.get(row.auth_source, row.auth_source))
    return {"id": row.id, "name": row.name, "email": row.email, "role": row.instance_role,
            "role_from_source": row.id in managed, "source_text": source, "source": row.auth_source,
            "source_name": AUTH_SOURCE_NAMES.get(row.auth_source, row.auth_source), "local": row.auth_source == "local",
            "disabled": row.disabled, "directory_gone": row.id in gone,  # plan 47
            "oneself": row.id == actor.id, "allowed": allowed,
            "last_login": relative_time(row.last_login_at) if row.last_login_at else i18n.translate(NEVER),
            "override": row.api_keys_override or "groups", "menu": _menu(row, allowed, mail_on),
            "invite": allowed.invite and mail_on}


def _named(request: Request) -> int | None:
    """The account whose dialogs the page draws: ?user=<id>, or the <id> of the form posted to
    /settings/users/<id>/<action> that came back refused."""
    return number(request.query_params.get("user") or str(request.path_params.get("user_id") or ""))


def _with_dialogs(db: Session, actor: User, person: dict[str, Any]) -> dict[str, Any]:
    """The account with what its dialogs need besides: the team projects a disable or delete leaves
    without an owner (P2)."""
    allowed, left_without_owner = person["allowed"], []
    if (allowed.disable or allowed.delete) and not person["disabled"]:
        left_without_owner = [project.name for project in
                              users_admin.projects_left_without_owner(db, actor, person["id"])]
    running = authors.running_of(db, person["id"]) if allowed.disable or allowed.delete else 0  # plan 82
    return {**person, "left_without_owner": left_without_owner, "running": running}


@page.section("users")
def users_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    allowed = users_admin.actions(db, user)
    rows = users_admin.list_users(db, user)
    sources = _sources(db, rows)
    mail_on = password_links.available(db, request.app.state.settings.public_origin)
    gone = frozenset(db.scalars(select(DirectoryGone.user_id)))  # accounts gone from LDAP (plan 47)
    people = [_person(user, row, allowed.get(row.id, users_admin.Actions()), sources, mail_on, gone) for row in rows]
    named = _named(request)
    chosen = next((_with_dialogs(db, user, person) for person in people if person["id"] == named and person["menu"]),
                  None)
    sso = [(str(provider.id), provider.name) for provider in sign_in_settings.providers(db)]
    return {"users": people, "chosen": chosen, "new_user_roles": INSTANCE_ROLES, "role_descriptions": ROLE_DESCRIPTIONS,
            "sso_providers": sso,
            "override_choices": OVERRIDE_CHOICES, "directory_keys": users_admin.DIRECTORY_KEYS,
            "min_password_length": accounts.MIN_PASSWORD_LENGTH, "max_name_length": accounts.MAX_NAME_LENGTH,
            "invitations": mail_on}


def _back(code: str) -> RedirectResponse:
    return RedirectResponse(f"/settings?section=users&saved={code}", status_code=303)


def _refused(request: Request, db: Session, user: User, refused: Invalid, *, user_id: int | None = None,
             action: str | None = None, fields: dict[str, str] | None = None,
             form: dict[str, Any] | None = None) -> Response:
    """The section again with the problems: at the fields of the action's dialog, drawn open; when
    the account's row does not offer the action (a request the page never sends), in the summary."""
    db.rollback()
    dialog, names = "add-user", fields
    if user_id is not None:
        allowed = users_admin.actions(db, user).get(user_id)
        dialog = f"user-{user_id}-{action}"
        if allowed is None or not getattr(allowed, _ALLOWED_BY[action]):
            dialog, names = None, {name: None for name in fields or {}}
    problems = problems_of(refused, names)
    return page.settings_page(request, db, user, "users", problems=problems, status_code=422, form=form,
                              open_form=opened_dialog(dialog, problems))


@router.post("/settings/users")
def add_user(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""), email: str = Form(""),
             role: str = Form("member"), password: str = Form(""), user: User = Depends(require_instance_admin),
             db: Session = Depends(get_db)) -> Response:
    origin = request.app.state.settings.public_origin
    invited = not password and password_links.available(db, origin)  # no password: an invitation (3. 12.)
    try:
        made = users_admin.create(db, user, name=name, email=email, role=role, password=password,
                                  ip=client_ip(request), invited=invited)
        letter = password_links.invite(db, user, made, public_origin=origin, ip=client_ip(request)) if invited else None
    except Invalid as refused:
        return _refused(request, db, user, refused, form={"name": name, "email": email, "role": role})
    db.commit()  # the account and its link first: no write waits for the mail server (review of 3. 12., 2)
    if letter is not None:
        failed = _sent(request, db, letter)
        if failed is not None:
            return page.settings_page(request, db, user, "users", problems=[failed], status_code=422)
    return _back("user_invited" if invited else "user_created")


def _sent(request: Request, db: Session, letter: Any) -> Problem | None:
    """Send an invitation already committed; the problem to show when it did not go (the account stays, to send it
    again from its menu)."""
    try:
        mail.deliver(db, letter, box=request.app.state.secret_box)
    except (mail.MailFailed, mail.NotConfigured) as failed:
        detail = failed.detail if isinstance(failed, mail.MailFailed) else "no mail server"
        return Problem(password_links.SEND_FAILED, values={"detail": detail})
    return None


@router.post("/settings/users/{user_id}/invite")
def invite_again(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    """The invitation again, for an account that has no password yet; the earlier link ends (3. 12.)."""
    origin = request.app.state.settings.public_origin
    allowed = users_admin.actions(db, user).get(user_id)
    if allowed is None or not allowed.invite or not password_links.available(db, origin):
        raise HTTPException(404)
    letter = password_links.invite(db, user, db.get(User, user_id), public_origin=origin, ip=client_ip(request))
    db.commit()
    failed = _sent(request, db, letter)  # not sent: said in the summary of the page (the row has no dialog for it)
    if failed is not None:
        return page.settings_page(request, db, user, "users", problems=[failed], status_code=422)
    return _back("user_invited")


@router.post("/settings/users/oidc")
def add_oidc_user(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""), email: str = Form(""),
                  provider_id: str = Form(""), user: User = Depends(require_instance_admin),
                  db: Session = Depends(get_db)) -> Response:
    """M17: an account for a provider made beforehand; its first sign-in there links it."""
    chosen = number(provider_id)
    try:
        if chosen is None:
            raise Invalid([FieldProblem("provider_id", users_admin.OPTION_UNKNOWN)])
        users_admin.create_oidc_account(db, user, email=email, name=name, provider_id=chosen, ip=client_ip(request))
    except Invalid as refused:
        db.rollback()
        problems = problems_of(refused)
        return page.settings_page(request, db, user, "users", problems=problems, status_code=422,
                                  form={"name": name, "email": email, "provider_id": provider_id},
                                  open_form=opened_dialog("add-sso-user", problems))
    db.commit()
    return _back("user_created")


@router.post("/settings/users/{user_id}/role")
def change_role(request: Request, user_id: int, _csrf: None = Depends(require_csrf), role: str = Form(""),
                user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    actor_id = user.id
    try:
        change = users_admin.set_role(db, user, user_id, role, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id=user_id, action="role", fields={"role": f"role-{user_id}"})
    db.commit()
    if change.changed and user_id == actor_id:  # one's own sessions ended with it, this one too (R3)
        return RedirectResponse("/login?saved=own_role_changed", status_code=303)
    return _back("user_role_changed" if change.changed else NOTHING_CHANGED)


@router.post("/settings/users/{user_id}/password")
def set_password(request: Request, user_id: int, _csrf: None = Depends(require_csrf), password: str = Form(""),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        users_admin.set_password(db, user, user_id, password, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id=user_id, action="password",
                        fields={"password": f"password-{user_id}"})
    db.commit()
    return _back("user_password_set")


@router.post("/settings/users/{user_id}/disable")
def disable_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        change = users_admin.disable(db, user, user_id, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused)
    db.commit()
    if not change.changed:
        return _back(NOTHING_CHANGED)
    return _back("user_disabled_left" if change.left_without_owner else "user_disabled")


@router.post("/settings/users/{user_id}/enable")
def enable_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    change = users_admin.enable(db, user, user_id, ip=client_ip(request))
    db.commit()
    return _back("user_enabled" if change.changed else NOTHING_CHANGED)


@router.post("/settings/users/{user_id}/delete")
def delete_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = Depends(get_db)) -> Response:
    try:
        report = users_admin.delete(db, user, user_id, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused)
    db.commit()
    return _back("user_deleted_left" if report.left_without_owner else "user_deleted")


@router.post("/settings/users/{user_id}/api-keys")
def save_api_keys_override(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                           api_keys_override: str = Form(""), user: User = Depends(require_instance_admin),
                           db: Session = Depends(get_db)) -> Response:
    """The account's exception for API keys of their own: "groups" (none), "allow" or "deny". An
    account from a directory may not have them at all (api_keys.may_own_keys), so its exception is
    shown locked; the domain refuses one for it (403)."""
    value = None if api_keys_override == "groups" else api_keys_override
    try:
        change = users_admin.set_api_keys_override(db, user, user_id, value, ip=client_ip(request))  # type: ignore[arg-type]
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id=user_id, action="api-keys",
                        fields={"api_keys_override": f"api_keys_override-{user_id}"})
    db.commit()
    return _back("user_api_keys_saved" if change.changed else NOTHING_CHANGED)
