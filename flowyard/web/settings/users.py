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

from datetime import tzinfo
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from ... import accounts, authors, i18n, instance_settings, mail, password_links, users_admin
from ...auth import external
from ...credentials import access
from ...i18n_keys import N_
from ...models import INSTANCE_ROLES, DirectoryGone, OidcProvider, User
from ...projects import FieldProblem, Invalid
from ...text_keys import by_name
from ..base import DB, client_ip, require_csrf, require_instance_admin
from ..forms import NOTHING_CHANGED, Problem, cards, problems_of
from ..my_account import AUTH_SOURCE_NAMES
from ..navigation import ROLE_NAMES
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
NO_SERVER = N_("the mail server is turned off")
# The dialogs with a field (#user-<id>-<action>), and the field of Actions that offers each.
_OFFERED_BY = {"role": "roles", "api-keys": "api_keys_override", "password": "password"}


def dialog_address(user_id: int, action: str) -> str:
    """The address that draws the account's dialogs and opens the one of `action`."""
    return f"/settings?section=users&user={user_id}#user-{user_id}-{action}"


def _menu(person: User, allowed: users_admin.Actions, mail_on: bool) -> list[dict[str, Any]]:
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


def _person(actor: User, user: User, allowed: users_admin.Actions, provider: OidcProvider | None, *, mail_on: bool,
            gone: bool, zone: tzinfo) -> dict[str, Any]:
    source = AUTH_SOURCE_NAMES.get(user.auth_source, user.auth_source)
    return {"id": user.id, "name": user.name, "email": user.email, "role": user.instance_role,
            "role_from_source": allowed.role_from_source,
            "source_text": i18n.translate_with(N_("SSO: {name}"), name=provider.name) if provider is not None else
            i18n.translate(source), "source": user.auth_source, "local": user.auth_source == "local",
            "disabled": user.disabled, "directory_gone": gone,  # plan 47
            "oneself": user.id == actor.id, "allowed": allowed,
            "last_login": relative_time(user.last_login_at, zone) if user.last_login_at else i18n.translate(NEVER),
            "override": user.api_keys_override or "groups", "menu": _menu(user, allowed, mail_on),
            "invite": allowed.invite and mail_on}


def _role_choices(roles: tuple[str, ...]) -> list[tuple[str, ...]]:
    return cards((role, ROLE_NAMES[role], ROLE_DESCRIPTIONS[role]) for role in roles)


def _named(request: Request) -> int | None:
    """The account whose dialogs the page draws: ?user=<id>, or the <id> of the form posted to
    /settings/users/<id>/<action> that came back refused."""
    return number(request.query_params.get("user") or str(request.path_params.get("user_id") or ""))


def _with_dialogs(db: Session, actor: User, person: dict[str, Any]) -> dict[str, Any]:
    """The account with what its dialogs need besides: the team projects a disable or delete leaves
    without an owner (P2), and the credentials of its personal project that others use."""
    allowed, left_without_owner = person["allowed"], []
    if (allowed.disable or allowed.delete) and not person["disabled"]:
        left_without_owner = [project.name for project in
                              users_admin.projects_left_without_owner(db, actor, person["id"])]
    running = authors.running_of(db, person["id"]) if allowed.disable or allowed.delete else 0  # plan 82
    return {**person, "left_without_owner": left_without_owner, "running": running,
            "lent": access.lent_by(db, person["id"]) if allowed.delete else []}


@page.section("users")
def users_context(request: Request, db: Session, user: User) -> dict[str, Any]:
    providers = external.Providers(db)
    mail_on = password_links.available(db, request.app.state.settings.public_origin)
    gone = set(db.scalars(select(DirectoryGone.user_id)))  # accounts gone from LDAP (plan 47)
    zone = instance_settings.time_zone(db)
    people = [_person(user, one, allowed, providers.of(one), mail_on=mail_on, gone=one.id in gone, zone=zone)
              for one, allowed in users_admin.listing(db, user)]
    named = _named(request)
    chosen = next((_with_dialogs(db, user, person) for person in people if person["id"] == named and person["menu"]),
                  None)
    return {"users": people, "chosen": chosen, "new_user_roles": INSTANCE_ROLES, "role_choices": _role_choices,
            "sso_providers": [(str(provider.id), provider.name) for provider in by_name(providers.all)],
            "override_choices": cards(OVERRIDE_CHOICES), "directory_keys": users_admin.DIRECTORY_KEYS,
            "min_password_length": accounts.MIN_PASSWORD_LENGTH, "max_name_length": accounts.MAX_NAME_LENGTH,
            "invitations": mail_on}


def _refused(request: Request, db: Session, user: User, refused: Invalid, user_id: int, action: str) -> Response:
    """The section again with the problems: at the field of the action's dialog, drawn open; when
    the account's row does not offer the action (a request the page never sends), in the summary."""
    db.rollback()
    allowed = users_admin.actions(db, user, user_id)
    if allowed is not None and getattr(allowed, _OFFERED_BY[action]):
        problems = problems_of(refused, suffix=f"-{user_id}")
    else:
        problems = [Problem(one.message, values=one.values) for one in refused.problems]
    return page.refused(request, db, user, "users", problems, dialog=f"user-{user_id}-{action}")


@router.post("/settings/users")
def add_user(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""), email: str = Form(""),
             role: str = Form("member"), password: str = Form(""), user: User = Depends(require_instance_admin),
             db: Session = DB) -> Response:
    origin = request.app.state.settings.public_origin
    invited = not password and password_links.available(db, origin)  # no password: an invitation (3. 12.)
    try:
        made = users_admin.create(db, user, name=name, email=email, role=role, password=password,
                                  ip=client_ip(request), invited=invited)
        letter = password_links.invite(db, user, made, public_origin=origin, ip=client_ip(request)) if invited else None
    except Invalid as refused:
        return page.refused(request, db, user, "users", problems_of(refused), dialog="add-user",
                            form={"name": name, "email": email, "role": role})
    db.commit()  # the account and its link first: no write waits for the mail server (review of 3. 12., 2)
    return page.back("users", "user_created") if letter is None else _send(request, db, user, letter)


def _send(request: Request, db: Session, user: User, letter: mail.Letter) -> Response:
    """Send an invitation already committed; why in the summary when it did not go (the account stays, to send it
    again from its menu)."""
    try:
        mail.deliver(db, letter, box=request.app.state.secret_box)
    except (mail.MailFailed, mail.NotConfigured) as failed:
        detail = failed.detail if isinstance(failed, mail.MailFailed) else i18n.translate(NO_SERVER)
        return page.refused(request, db, user, "users", [Problem(password_links.SEND_FAILED, values={"detail": detail})])
    return page.back("users", "user_invited")


@router.post("/settings/users/{user_id}/invite")
def invite_again(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    """The invitation again, for an account that has no password yet; the earlier link ends (3. 12.)."""
    origin = request.app.state.settings.public_origin
    allowed = users_admin.actions(db, user, user_id)
    if allowed is None or not allowed.invite or not password_links.available(db, origin):
        raise HTTPException(404)
    letter = password_links.invite(db, user, db.get(User, user_id), public_origin=origin, ip=client_ip(request))
    db.commit()
    return _send(request, db, user, letter)


@router.post("/settings/users/oidc")
def add_oidc_user(request: Request, _csrf: None = Depends(require_csrf), name: str = Form(""), email: str = Form(""),
                  provider_id: str = Form(""), user: User = Depends(require_instance_admin),
                  db: Session = DB) -> Response:
    """M17: an account for a provider made beforehand; its first sign-in there links it."""
    chosen = number(provider_id)
    try:
        if chosen is None:
            raise Invalid([FieldProblem("provider_id", users_admin.OPTION_UNKNOWN)])
        users_admin.create_oidc_account(db, user, email=email, name=name, provider_id=chosen, ip=client_ip(request))
    except Invalid as refused:
        problems = problems_of(refused, {"name": "sso-name", "email": "sso-email"})  # beside Add user's own
        return page.refused(request, db, user, "users", problems, dialog="add-sso-user",
                            form={"name": name, "email": email, "provider_id": provider_id})
    db.commit()
    return page.back("users", "user_created")


@router.post("/settings/users/{user_id}/role")
def change_role(request: Request, user_id: int, _csrf: None = Depends(require_csrf), role: str = Form(""),
                user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        change = users_admin.set_role(db, user, user_id, role, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id, "role")
    db.commit()
    if change.changed and user_id == user.id:  # one's own sessions ended with it, this one too (R3)
        return RedirectResponse("/login?saved=own_role_changed", status_code=303)
    return page.back("users", "user_role_changed" if change.changed else NOTHING_CHANGED)


@router.post("/settings/users/{user_id}/password")
def set_password(request: Request, user_id: int, _csrf: None = Depends(require_csrf), password: str = Form(""),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        users_admin.set_password(db, user, user_id, password, ip=client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id, "password")
    db.commit()
    return page.back("users", "user_password_set")


@router.post("/settings/users/{user_id}/disable")
def disable_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                 user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        change = users_admin.disable(db, user, user_id, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "users", problems_of(refused))
    db.commit()
    if not change.changed:
        return page.back("users", NOTHING_CHANGED)
    return page.back("users", "user_disabled_left" if change.left_without_owner else "user_disabled")


@router.post("/settings/users/{user_id}/enable")
def enable_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    change = users_admin.enable(db, user, user_id, ip=client_ip(request))
    db.commit()
    return page.back("users", "user_enabled" if change.changed else NOTHING_CHANGED)


@router.post("/settings/users/{user_id}/delete")
def delete_user(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                user: User = Depends(require_instance_admin), db: Session = DB) -> Response:
    try:
        report = users_admin.delete(db, user, user_id, ip=client_ip(request))
    except Invalid as refused:
        return page.refused(request, db, user, "users", problems_of(refused))
    db.commit()
    return page.back("users", "user_deleted_left" if report.left_without_owner else "user_deleted")


@router.post("/settings/users/{user_id}/api-keys")
def save_api_keys_override(request: Request, user_id: int, _csrf: None = Depends(require_csrf),
                           api_keys_override: str = Form(""), user: User = Depends(require_instance_admin),
                           db: Session = DB) -> Response:
    """The account's exception for API keys of their own: "groups" (none), "allow" or "deny". An
    account from a directory may not have them at all (api_keys.may_own_keys), so its exception is
    shown locked; the domain refuses one for it (403)."""
    value = None if api_keys_override == "groups" else api_keys_override
    try:
        change = users_admin.set_api_keys_override(db, user, user_id, value, ip=client_ip(request))  # type: ignore[arg-type]
    except Invalid as refused:
        return _refused(request, db, user, refused, user_id, "api-keys")
    db.commit()
    return page.back("users", "user_api_keys_saved" if change.changed else NOTHING_CHANGED)
