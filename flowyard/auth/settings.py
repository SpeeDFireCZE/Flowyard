# SPDX-License-Identifier: AGPL-3.0-or-later
"""How people sign in, as an admin of the instance sets it up (design of sign-in through LDAP and
OpenID Connect, S1, S2, S11, S16 and section 4): local sign-in on or off, one LDAP directory and any
number of OpenID Connect providers. Settings, manage.py and the sign-in read and change them here.

- Only an admin of the instance, or manage.py (users_admin.SYSTEM), changes them: roles.Forbidden
  with SIGN_IN_FORBIDDEN for anybody else, before anything is written. Reading asks for no right:
  the pages decide who sees what (an admin reads the settings without their secrets).
- A change is checked as a whole (flowyard.auth.checks): Invalid names the problem of every field,
  one per field. None in `changes` keeps a field; an unknown field or a value of the wrong kind is
  a programming error (TypeError, ValueError).
- The bind password of the directory and the client secrets are stored encrypted (SecretBox): the
  sign-in reads them through ldap_bind_password() and provider_secret(), and nothing else shows
  them. An empty secret keeps the stored one. A new target - the directory's address, security,
  certificate check or bind DN, a provider's issuer - needs the secret again (S11), so a stored
  secret never goes to a server it was not entered for.
- Turning LDAP, a provider or local sign-in off, and deleting a provider, ends the sessions of the
  accounts it signs in (S16): every LDAP account, the accounts of that provider, the local accounts
  but the admins. sessions_to_end() counts them beforehand with the same selection.
- Every change records its audit event in the caller's transaction (auth.settings_changed,
  oidc.provider_created, oidc.provider_updated, oidc.provider_deleted); a secret only by name, in
  the list "changed". A save that changes nothing records nothing."""
# Adapted from Flowyard's prototype (same author): the write-only bind password and the rule that a new target needs it
# again.
from __future__ import annotations

import dataclasses
import json
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, false, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, instance_settings, projects, roles
from ..db import WAYS_OF_SIGNING_IN, hold, savepoint
from ..i18n_keys import N_
from ..instance_settings import LDAP_DEFAULTS, LDAP_KEY_PREFIX, LDAP_PASSWORD_KEY, LOCAL_SIGN_IN_KEY
from ..models import ADMIN_ROLES, Group, OidcProvider, Setting, User, UserSession, utcnow
from ..projects import FieldProblem, Invalid, NotFound
from ..secret_box import SecretBox
from ..text_keys import by_name
from ..users_admin import Actor, SystemActor
from .checks import (ISSUER_TAKEN, LDAP_FIELDS, LDAP_TARGET, MAX_SECRET, PASSWORD_AGAIN, PROVIDER_DEFAULTS,
                     PROVIDER_FIELDS, TOO_LONG, check_fields, client_secret_problem, in_order, ldap_values,
                     provider_problems, secret_of, taken)

SIGN_IN_FORBIDDEN = N_("Only an admin of the instance changes how people sign in.")


@dataclasses.dataclass(frozen=True)
class LdapConfig:
    """The LDAP directory as stored (instance_settings.LDAP_DEFAULTS while nothing is):
    bind_password_set says whether a bind password is stored, never the password. A mapping to a
    group that no longer exists is left out."""

    enabled: bool
    server_url: str
    security: str
    verify_certificate: bool
    bind_dn: str
    base_dn: str
    user_filter: str
    email_attribute: str
    name_attribute: str
    group_base_dn: str
    group_filter: str
    required_group: str
    mappings: list[dict[str, Any]]
    bind_password_set: bool


# --- reading ------------------------------------------------------------------------------------------

def _decode(text: str | None, default: Any) -> Any:
    if text is None:
        return default
    if isinstance(default, bool):
        return text == "1"
    if isinstance(default, list):
        try:
            value = json.loads(text)
        except ValueError:
            return default
        return value if isinstance(value, list) else default
    return text


def _encode(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, list):
        return json.dumps(value)
    return value


def _existing(db: Session, mappings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The mappings without those to a group that no longer exists."""
    ids = {row["group_id"] for row in mappings if "group_id" in row}
    found = set(db.scalars(select(Group.id).where(Group.id.in_(ids)))) if ids else set()
    return [row for row in mappings if "group_id" not in row or row["group_id"] in found]


def load_ldap(db: Session) -> LdapConfig:
    keys = [LDAP_KEY_PREFIX + field for field in LDAP_FIELDS] + [LDAP_PASSWORD_KEY]
    stored = {row.key: row for row in db.scalars(select(Setting).where(Setting.key.in_(keys)))}
    values = {field: _decode(row.value if (row := stored.get(LDAP_KEY_PREFIX + field)) is not None else None, default)
              for field, default in LDAP_DEFAULTS.items()}
    values["mappings"] = _existing(db, values["mappings"])
    password = stored.get(LDAP_PASSWORD_KEY)
    return LdapConfig(**values, bind_password_set=password is not None and password.is_secret)


def ldap_bind_password(db: Session, box: SecretBox) -> str | None:
    """The stored bind password, to bind with; None while none is stored."""
    return instance_settings.get_secret(db, LDAP_PASSWORD_KEY, box)


def providers(db: Session) -> list[OidcProvider]:
    """Every provider, by the folded name."""
    return by_name(db.scalars(select(OidcProvider)))


def get_provider(db: Session, provider_id: int) -> OidcProvider:
    """The provider; NotFound for any other id."""
    provider = projects.by_id(db, OidcProvider, provider_id)
    if provider is None:
        raise NotFound()
    return provider


def callback_address(public_origin: str | None, provider_id: int) -> str | None:
    """The address a provider sends people back to (its redirect URI); None without FLOWYARD_PUBLIC_URL."""
    return f"{public_origin}/auth/oidc/{provider_id}/callback" if public_origin else None


def provider_secret(provider: OidcProvider, box: SecretBox) -> str | None:
    """The provider's client secret, to ask for tokens with; None while none is stored."""
    return box.decrypt(provider.client_secret) if provider.client_secret else None


def _provider_values(provider: OidcProvider | None) -> dict[str, Any]:
    if provider is None:
        return {field: list(value) if isinstance(value, list) else value for field, value in PROVIDER_DEFAULTS.items()}
    return {field: getattr(provider, field) if field != "internal_url" else provider.internal_url or ""
            for field in PROVIDER_FIELDS}


def public_settings(db: Session) -> dict[str, Any]:
    """The sign-in settings as Settings shows them, to an admin too: of a secret only whether it
    is stored (bind_password_set, client_secret_set)."""
    return {"local_enabled": instance_settings.local_sign_in_enabled(db),
            "ldap": dataclasses.asdict(load_ldap(db)),
            "providers": [{"id": provider.id, **_provider_values(provider), "mappings": _existing(db, provider.mappings),
                           "client_secret_set": provider.client_secret is not None} for provider in providers(db)]}


# --- S16: the sessions a change ends --------------------------------------------------------------------

def _provider_accounts(provider: OidcProvider) -> ColumnElement[bool]:
    """The accounts of the provider: "<issuer>|<subject>", or created to be linked through it."""
    prefix = f"{provider.issuer}|"
    # substr, not LIKE: SQLite's LIKE ignores case, and an issuer may hold % or _.
    return and_(User.auth_source == "oidc", or_(func.substr(User.external_id, 1, len(prefix)) == prefix,
                                                User.link_provider_id == provider.id))


def _live_sessions(db: Session, *, ldap: bool = False, provider_id: int | None = None,
                   local: bool = False) -> ColumnElement[bool]:
    """The live sessions of every LDAP account (ldap), of the accounts of a provider (provider_id; an unknown one has
    none), of the local accounts but the admins (local)."""
    found = [false()]
    if ldap:
        found.append(User.auth_source == "ldap")
    if (provider := projects.by_id(db, OidcProvider, provider_id)) is not None:
        found.append(_provider_accounts(provider))
    if local:
        found.append(and_(User.auth_source == "local", User.instance_role.not_in(ADMIN_ROLES)))
    return and_(UserSession.user_id.in_(select(User.id).where(or_(*found))), UserSession.expires_at > utcnow())


def sessions_to_end(db: Session, **off: Any) -> int:
    """How many sessions turning these (as _live_sessions has them) off would end."""
    return db.scalar(select(func.count()).select_from(UserSession).where(_live_sessions(db, **off))) or 0


def _end_sessions(db: Session, **off: Any) -> int:
    """End the sessions sessions_to_end() counts; how many it ended."""
    return db.execute(delete(UserSession).where(_live_sessions(db, **off))
                      .execution_options(synchronize_session=False)).rowcount or 0


# --- who and the audit ---------------------------------------------------------------------------------

def require_admin(actor: Actor) -> None:
    """Forbidden unless the actor may change sign-in (an admin, or the system)."""
    if not isinstance(actor, SystemActor):
        roles.require_admin(actor, SIGN_IN_FORBIDDEN)


def _alone(db: Session, actor: Actor) -> None:
    """One change of the ways of signing in at a time, which decides on what the one before wrote: two admins at once
    turned the last two ways off. It waits for the sign-ins under way, so it ends their sessions too (audit of
    24. 12. 2026)."""
    require_admin(actor)
    hold(db, WAYS_OF_SIGNING_IN)
    require_admin(actor)


def _change_details(before: dict[str, Any], after: dict[str, Any], changed: list[str]) -> dict[str, Any]:
    """What changed (a secret too, by name) and the values before and after (never of a secret)."""
    shown = [field for field in changed if field in after]
    return {"changed": changed, "from": {field: before[field] for field in shown},
            "to": {field: after[field] for field in shown}}


# --- local sign-in ------------------------------------------------------------------------------------

NO_WAY_LEFT = N_("Keep one way of signing in on: turn another on first.")


def _another_way_on(db: Session, *, local: bool = True) -> bool:
    """Whether a way of signing in is on (review of plan 05, M4): local passwords (unless `local` is False: the one
    being turned off), LDAP, a provider."""
    return (local and instance_settings.local_sign_in_enabled(db)) or load_ldap(db).enabled or any(
        provider.enabled for provider in providers(db))


def _keep_a_way(db: Session, actor: Actor, *, ip: str | None, cause: str) -> None:
    """A change that left no way of signing in on turns local sign-in on with it (the owner, 8. 12., variant A: when
    local sign-in would be the only way that works); audited as Flowyard's, with what caused it ("ldap",
    "provider:<id>")."""
    if _another_way_on(db):
        return
    instance_settings.set(db, LOCAL_SIGN_IN_KEY, _encode(True))
    audit.record(db, "auth.settings_changed", actor=actor, target_type="settings", target_id=LOCAL_SIGN_IN_KEY, ip=ip,
                 details={**_change_details({"local_enabled": False}, {"local_enabled": True}, ["local_enabled"]),
                          "automatic": True, "because": cause})


def set_local_enabled(db: Session, actor: Actor, enabled: bool, *, ip: str | None) -> bool:
    """Turn sign-in with local passwords on or off; whether it changed. Off ends the sessions of
    the local accounts but the admins (S16), who still sign in at /login?local=1."""
    _alone(db, actor)
    if not isinstance(enabled, bool):
        raise TypeError("enabled must be True or False")
    before = instance_settings.local_sign_in_enabled(db)
    if before == enabled:
        return False
    if not enabled and not _another_way_on(db, local=False):
        raise Invalid([FieldProblem("enabled", NO_WAY_LEFT)])
    instance_settings.set(db, LOCAL_SIGN_IN_KEY, _encode(enabled))
    ended = 0 if enabled else _end_sessions(db, local=True)
    audit.record(db, "auth.settings_changed", actor=actor, target_type="settings", target_id=LOCAL_SIGN_IN_KEY, ip=ip,
                 details={**_change_details({"local_enabled": before}, {"local_enabled": enabled}, ["local_enabled"]),
                          "sessions_ended": ended})
    return True


# --- LDAP ------------------------------------------------------------------------------------------------

def save_ldap(db: Session, actor: Actor, changes: dict[str, Any], *, box: SecretBox, ip: str | None,
              demo: bool = False) -> LdapConfig:
    """Change the LDAP settings: the fields of LdapConfig (but bind_password_set), bind_password
    (empty: keep the stored one) and forget_bind_password. With `demo` (a demo directory stands in
    for a real one, S8) LDAP is turned on without an address. Turning LDAP off ends the sessions of
    every LDAP account (S16)."""
    _alone(db, actor)
    check_fields(changes, (*LDAP_FIELDS, "bind_password", "forget_bind_password"))
    before = load_ldap(db)
    values, found = ldap_values(db, dataclasses.asdict(before), changes, demo=demo)
    password, forget = secret_of(changes, "bind_password"), taken(changes, "forget_bind_password", False)
    if len(password) > MAX_SECRET:
        found.append(FieldProblem("bind_password", TOO_LONG, {"max": MAX_SECRET}))
    elif not password and not forget and before.bind_password_set and \
            any(values[field] != getattr(before, field) for field in LDAP_TARGET):
        found.append(FieldProblem("bind_password", PASSWORD_AGAIN))
    problems = in_order(found, (*LDAP_FIELDS, "bind_password"))
    if problems:
        raise Invalid(problems)
    changed = [field for field in LDAP_FIELDS if values[field] != getattr(before, field)]
    for field in changed:
        instance_settings.set(db, LDAP_KEY_PREFIX + field, _encode(values[field]))
    if password:
        instance_settings.set_secret(db, LDAP_PASSWORD_KEY, password, box)
        changed.append("bind_password")
    elif forget and instance_settings.remove(db, LDAP_PASSWORD_KEY):
        changed.append("bind_password")
    if not changed:
        return before
    turned_off = before.enabled and not values["enabled"]
    ended = _end_sessions(db, ldap=True) if turned_off else 0
    audit.record(db, "auth.settings_changed", actor=actor, target_type="settings", target_id="ldap", ip=ip,
                 details={**_change_details(dataclasses.asdict(before), values, changed), "sessions_ended": ended})
    if turned_off:
        _keep_a_way(db, actor, ip=ip, cause="ldap")
    return load_ldap(db)


# --- OpenID Connect providers -------------------------------------------------------------------------

def _write(db: Session, provider: OidcProvider | None, values: dict[str, Any], changed: list[str], secret: str,
           box: SecretBox) -> OidcProvider:
    """Insert or update the provider; another request taking the issuer meanwhile is Invalid."""
    try:
        with savepoint(db):
            if provider is None:
                provider = OidcProvider(**values)
                db.add(provider)
            for field in changed:
                setattr(provider, field, values[field])
            if secret:
                provider.client_secret = box.encrypt(secret)
            provider.updated_at = utcnow()
            db.flush()
    except IntegrityError:
        raise Invalid([FieldProblem("issuer", ISSUER_TAKEN)]) from None
    return provider


def _checked_provider(db: Session, provider_id: int | None, changes: dict[str, Any], *, public_origin: str | None
                      ) -> tuple[OidcProvider | None, dict[str, Any], dict[str, Any], str]:
    """(the provider or None, its values before, the cleaned values after `changes`, the secret typed); Invalid with
    the problems of the fields. With only an internal address, the issuer is found here (plan 68)."""
    check_fields(changes, (*PROVIDER_FIELDS, "client_secret"))
    provider = None if provider_id is None else get_provider(db, provider_id)
    before = _provider_values(provider)
    if not changes.get("issuer", before["issuer"]):
        db.commit()  # the connection goes back to the pool while the provider is asked for its issuer
    values = {field: taken(changes, field, before[field]) for field in PROVIDER_FIELDS}
    secret = secret_of(changes, "client_secret")
    found = provider_problems(db, provider, values, changes, public_origin=public_origin)
    found.append(client_secret_problem(provider, before, values, secret))
    problems = in_order(found, (*PROVIDER_FIELDS[:2], "internal_url", "client_id", "client_secret", *PROVIDER_FIELDS[3:-1]))
    if problems:
        raise Invalid(problems)
    return provider, before, values, secret


def provider_for_test(db: Session, actor: Actor, provider_id: int | None, changes: dict[str, Any], *, box: SecretBox,
                      public_origin: str | None) -> tuple[OidcProvider, str | None]:
    """What Test the connection tries (plan 68): the form's cleaned values (with an issuer found) as a provider that
    is not stored, and the secret to send: the one typed, else the stored one, which comes only past the checks of a
    save (never to a new issuer or internal address). Invalid as save_provider; nothing is written."""
    require_admin(actor)
    provider, _before, values, secret = _checked_provider(db, provider_id, changes, public_origin=public_origin)
    tried = OidcProvider(**{**values, "internal_url": values["internal_url"] or None})
    if not secret and provider is not None:
        return tried, provider_secret(provider, box)
    return tried, secret or None


def save_provider(db: Session, actor: Actor, provider_id: int | None, changes: dict[str, Any], *, box: SecretBox,
                  public_origin: str | None, ip: str | None) -> OidcProvider:
    """Create a provider (provider_id None) or change one: the fields of PROVIDER_FIELDS and
    client_secret (empty: keep the stored one). A provider is turned on only with a public address
    (public_origin, FLOWYARD_PUBLIC_URL), to which it sends people back. Turning one off, or another
    issuer, ends the sessions of its accounts (S16)."""
    require_admin(actor)
    _provider, _before, values, _secret = _checked_provider(db, provider_id, changes, public_origin=public_origin)
    _alone(db, actor)  # with the issuer found: nobody who signs in waits for the provider's answer to it
    provider, before, values, secret = _checked_provider(db, provider_id, {**changes, "issuer": values["issuer"]},
                                                         public_origin=public_origin)
    changed = [field for field in PROVIDER_FIELDS if provider is None or values[field] != before[field]]
    if provider is not None and not changed and not secret:
        return provider
    # Selected by the old issuer, before the change writes a new one: with that they are nobody's, and a provider turned
    # off later did not end them (audit of 24. 12. 2026).
    turned_off = provider is not None and before["enabled"] and not values["enabled"]
    ended = _end_sessions(db, provider_id=provider.id) if turned_off or provider is not None and "issuer" in changed else 0
    saved = _write(db, provider, {**values, "internal_url": values["internal_url"] or None}, changed, secret, box)
    changed += ["client_secret"] if secret else []
    if provider is None:
        audit.record(db, "oidc.provider_created", actor=actor, target_type="oidc_provider", target_id=saved.id, ip=ip,
                     details={"changed": changed, "to": values})
    else:
        audit.record(db, "oidc.provider_updated", actor=actor, target_type="oidc_provider", target_id=saved.id, ip=ip,
                     details={**_change_details(before, values, changed), "sessions_ended": ended})
        if turned_off:
            _keep_a_way(db, actor, ip=ip, cause=f"provider:{saved.id}")
    return saved


def delete_provider(db: Session, actor: Actor, provider_id: int, *, ip: str | None) -> None:
    """Delete a provider: the sessions of its accounts end (S16), the accounts stay (one created
    to be linked through it is no longer linked: link_provider_id NULL). A provider with the same
    issuer later finds them again by "<issuer>|<subject>"."""
    _alone(db, actor)
    provider = get_provider(db, provider_id)
    was_on = provider.enabled
    ended = _end_sessions(db, provider_id=provider.id)
    details = {"name": provider.name, "issuer": provider.issuer, "sessions_ended": ended}
    if not db.execute(delete(OidcProvider).where(OidcProvider.id == provider.id)).rowcount:
        raise NotFound()
    from ..notifications import events

    events.forget(db, f"signin:oidc:{provider.id}")  # a new provider with this id starts from nothing (review I6)
    audit.record(db, "oidc.provider_deleted", actor=actor, target_type="oidc_provider", target_id=provider_id, ip=ip,
                 details=details)
    if was_on:
        _keep_a_way(db, actor, ip=ip, cause=f"provider:{provider_id}")
