# SPDX-License-Identifier: AGPL-3.0-or-later
"""Accounts from an LDAP directory or an OpenID Connect provider: the rules both share (design of
sign-in through LDAP and OpenID Connect, S3-S6, S11-S15, S18 and section 4). flowyard.auth.ldap and
flowyard.auth.oidc check the password or the tokens, describe the person as an Identity and call
sign_in() with the Rules of the source (rules_for_ldap, rules_for_provider).

- An account is the one of (source, external id): the entry's normalized DN for LDAP (S18),
  "<issuer>|<subject>" for a provider (oidc_external_id). It is never found by its e-mail (S12),
  and the e-mail stored when it was created does not change.
- The first sign-in through a provider links the account an admin created for it beforehand
  (users_admin.create_oidc_account; user.linked_to_oidc): only through that provider and only with a
  verified e-mail equal to its own. Otherwise it creates an account with the role member, no
  password and its personal project (user.created_from_ldap, user.created_from_oidc): through LDAP
  for anybody the user filter lets through (the filter is the limit), through a provider only when
  it has required groups or allowed domains (S3, M17). A new account needs a verified e-mail
  (email_verified, or a provider trusted without it, S12); an e-mail another account has is
  refused, never merged.
- At every sign-in, of an account created beforehand too: one of the required groups, and an
  allowed domain of a verified e-mail; both when both are set (S13). A source that sent no groups
  is in none of them.
- Then the sync: the memberships the mappings give are added, and those the source made
  (group_members.source "ldap" or "oidc:<provider id>") that they no longer give are removed; a
  manual membership stays, in a mapped group too (S4; group.synced). With "-> admin" rows the
  source decides the role, admin or member (S14; user.role_changed, which ends the account's
  sessions like every new role, R3); never owner (S11). A source that sent no groups (groups None)
  changes neither (S5.2). Then user.login.
- A refusal is Refused(reason): user.sign_in_refused {reason, source, provider_id, external_id}
  with the detail in the log only. The reasons are REASONS; not_found_in_directory is
  flowyard.auth.ldap's, through refuse(). A source turned off (LDAP off, a provider disabled or
  gone), an identity not of its provider and an external id longer than MAX_EXTERNAL_ID_BYTES (R8)
  are not_allowed. Nothing is written before a refusal but its audit event and, when the account
  that signed in may no longer, the end of its sessions: the caller commits them.
- role_managed_by_source() tells users_admin that the source decides an account's role (R4).

Two sign-ins at once: the account is locked (FOR NO KEY UPDATE; on SQLite a no-op UPDATE takes
the database's write lock) and read again before it is checked and synced, and its memberships
after it, ORDER BY group_id: the accounts first, then the member rows, as users_admin does. Two
first sign-ins of one person meet at the unique keys of users, and the second signs into the
account of the first."""
# Adapted from Jellyscope (jellyscope/accounts.py from_jellyfin and jellyscope/web/login.py
# _sign_in_through_jellyfin, same author): an account from the source without a password, its
# rights taken over at every sign-in, and a refusal by the source that leaves the account as it is.
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterable
from typing import Any, Literal

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import accounts, audit, projects, web_sessions
from ..db import savepoint
from ..models import Group, GroupMember, OidcProvider, User, utcnow
from .checks import normalize_dn
from .settings import LdapConfig, load_ldap

log = logging.getLogger("flowyard.auth.external")

SOURCES = ("ldap", "oidc")
# The unique index of users (auth_source, external_id) holds this much on PostgreSQL too (R8).
MAX_EXTERNAL_ID_BYTES = 1000
# How much of an external id an audit event of a refusal keeps.
AUDIT_EXTERNAL_ID = 200
EMAIL_CONFLICT = "email_conflict"
NOT_ALLOWED = "not_allowed"
EMAIL_NOT_VERIFIED = "email_not_verified"
DISABLED = "disabled"
NOT_FOUND_IN_DIRECTORY = "not_found_in_directory"
REASONS = (EMAIL_CONFLICT, NOT_ALLOWED, EMAIL_NOT_VERIFIED, DISABLED, NOT_FOUND_IN_DIRECTORY)


@dataclasses.dataclass(frozen=True)
class Identity:
    """A person as the source describes them once it checked the password or the tokens.
    external_id: the entry's DN (normalized by sign_in) or "<issuer>|<subject>"; email_verified:
    the provider's claim (the directory's e-mail is trusted anyway); groups: the DNs of the entry's
    groups or the values of the groups claim, None when the source sent none."""

    source: Literal["ldap", "oidc"]
    provider_id: int | None
    external_id: str
    email: str | None
    email_verified: bool
    name: str | None
    groups: list[str] | None

    def __post_init__(self) -> None:
        if self.source not in SOURCES:
            raise ValueError(f"unknown source {self.source!r}")
        if (self.source == "oidc") != (self.provider_id is not None):
            raise ValueError("an identity from a provider names the provider, one from LDAP none")


@dataclasses.dataclass(frozen=True)
class Mapping:
    """A mapping row: the group's DN or the claim's value gives a group of Flowyard (group_id) or
    the role admin, never the role owner (S11)."""

    value: str
    group_id: int | None = None
    role: Literal["admin"] | None = None

    def __post_init__(self) -> None:
        if (self.group_id is None) == (self.role is None) or self.role not in (None, "admin"):
            raise ValueError("a mapping gives a group or the role admin")


@dataclasses.dataclass(frozen=True)
class Rules:
    """Who of a source gets in, and what they get: one of the required_groups, a verified e-mail of
    one of the allowed_domains (lower case), the mappings, whether an e-mail without email_verified
    counts as verified, and whether a person without an account gets one."""

    required_groups: list[str]
    allowed_domains: list[str]
    mappings: list[Mapping]
    trust_email_without_verified: bool
    creates_accounts: bool


class Refused(Exception):
    """The sign-in is refused; `reason` is one of REASONS. Its audit event is in the session."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# --- the rules of a source ------------------------------------------------------------------------

def _mappings(rows: Iterable[dict[str, Any]], key: str) -> list[Mapping]:
    """The stored mapping rows; a row that gives neither a group nor admin (one written past the
    checks of flowyard.auth.checks, such as "-> owner") counts for nothing."""
    found = []
    for row in rows:
        value, group_id, role = row.get(key), row.get("group_id"), row.get("role")
        if isinstance(value, str) and ((type(group_id) is int and role is None) or (group_id is None and role == "admin")):
            found.append(Mapping(value, group_id=group_id, role=role))
    return found


def rules_for_ldap(config: LdapConfig) -> Rules:
    """LDAP: an account for anybody the user filter lets through, in the required group if one is
    set; the directory's e-mail counts as verified. The DNs are stored normalized already."""
    return Rules(required_groups=[config.required_group] if config.required_group else [], allowed_domains=[],
                 mappings=_mappings(config.mappings, "group"), trust_email_without_verified=True,
                 creates_accounts=True)


def rules_for_provider(provider: OidcProvider) -> Rules:
    """A provider: new accounts only when it has required groups or allowed domains (S3, M17)."""
    required = list(provider.required_groups or [])
    domains = [domain.lower() for domain in provider.allowed_domains or []]
    return Rules(required_groups=required, allowed_domains=domains, mappings=_mappings(provider.mappings or [], "claim"),
                 trust_email_without_verified=bool(provider.trust_email_without_verified),
                 creates_accounts=bool(required or domains))


def oidc_external_id(provider: OidcProvider, subject: str) -> str:
    """The external id of the provider's subject (an issuer has no "|", checks.ISSUER_FORM)."""
    return f"{provider.issuer}|{subject}"


def provider_of(db: Session, user: User) -> OidcProvider | None:
    """The provider an OpenID Connect account signs in through: the one of its issuer, or the one
    it is to be linked through; None for any other account and when the provider is gone."""
    if user.auth_source != "oidc":
        return None
    if user.external_id is not None:
        issuer = user.external_id.split("|", 1)[0]
        return db.scalar(select(OidcProvider).where(OidcProvider.issuer == issuer))
    return db.get(OidcProvider, user.link_provider_id) if user.link_provider_id is not None else None


def _source_key(user: User) -> str | None:
    if user.auth_source == "ldap":
        return "ldap"
    if user.auth_source == "oidc":
        return f"issuer {user.external_id.split('|', 1)[0]}" if user.external_id else f"link {user.link_provider_id}"
    return None


def _decides_roles(db: Session, user: User) -> bool:
    if user.auth_source == "ldap":
        rules = rules_for_ldap(load_ldap(db))
    else:
        provider = provider_of(db, user)
        if provider is None:
            return False
        rules = rules_for_provider(provider)
    return any(mapping.role == "admin" for mapping in rules.mappings)


def role_managed_by_source(db: Session, user: User) -> bool:
    """R4, S14: whether the account's source decides its role ("-> admin" rows in its mappings),
    so that nobody changes it by hand. False for a local account."""
    return _source_key(user) is not None and _decides_roles(db, user)


def accounts_with_managed_roles(db: Session, users: Iterable[User]) -> set[int]:
    """The ids of the accounts whose role their source decides (role_managed_by_source for a list:
    each source is read once)."""
    known: dict[str, bool] = {}
    managed = set()
    for user in users:
        key = _source_key(user)
        if key is not None and key not in known:
            known[key] = _decides_roles(db, user)
        if key is not None and known[key]:
            managed.add(user.id)
    return managed


# --- refusals -------------------------------------------------------------------------------------

def refuse(db: Session, reason: str, *, source: str, ip: str | None, detail: str, provider_id: int | None = None,
           external_id: str | None = None, email: str | None = None, account: User | None = None,
           signed_in: bool = False) -> Refused:
    """Record a refusal (user.sign_in_refused) and log its detail; returns the exception to raise.
    `account` is the account it concerns (the event's target); `signed_in` says it is the person's
    own, whose sessions end as they may no longer sign in. `email` names an unknown person."""
    details: dict[str, Any] = {"reason": reason, "source": source}
    if provider_id is not None:
        details["provider_id"] = provider_id
    if external_id is not None:
        details["external_id"] = external_id[:AUDIT_EXTERNAL_ID]
    if signed_in and account is not None:
        details["sessions_ended"] = web_sessions.revoke_user_sessions(db, account.id)
    audit.record(db, "user.sign_in_refused", actor=account if signed_in else None,
                 actor_email=None if signed_in else email, target_type="user" if account is not None else None,
                 target_id=account.id if account is not None else None, details=details, ip=ip)
    log.warning("sign-in through %s refused (%s) for %r: %s", source if provider_id is None else f"provider {provider_id}",
                reason, (external_id or "")[:AUDIT_EXTERNAL_ID], detail)
    return Refused(reason)


def _refuse(db: Session, identity: Identity, reason: str, detail: str, *, ip: str | None, account: User | None = None,
            signed_in: bool = False) -> Refused:
    return refuse(db, reason, source=identity.source, ip=ip, detail=detail, provider_id=identity.provider_id,
                  external_id=identity.external_id, email=_address(identity), account=account, signed_in=signed_in)


# --- the checks -----------------------------------------------------------------------------------

def _address(identity: Identity) -> str | None:
    """The identity's e-mail as accounts store it; None when it sent none or no address."""
    if not identity.email or accounts.email_problem(identity.email) is not None:
        return None
    return accounts.normalize_email(identity.email)


def _verified(identity: Identity, rules: Rules) -> bool:
    return _address(identity) is not None and (identity.email_verified or rules.trust_email_without_verified)


def _normalized(identity: Identity) -> Identity | None:
    """The identity with its LDAP DNs normalized (S18; a group that is no DN is left out); None
    when its external id is no DN, or empty."""
    if identity.source != "ldap":
        return identity if identity.external_id else None
    try:
        external_id = normalize_dn(identity.external_id)
    except ValueError:
        return None
    groups = None
    if identity.groups is not None:
        groups = []
        for group in identity.groups:
            try:
                groups.append(normalize_dn(group))
            except ValueError:
                continue
    return dataclasses.replace(identity, external_id=external_id, groups=groups) if external_id else None


def _source_problem(db: Session, identity: Identity) -> str | None:
    """Why the identity's source signs nobody in now (turned off, gone, not its provider), or None."""
    if identity.source == "ldap":
        return None if load_ldap(db).enabled else "LDAP is turned off"
    provider = db.get(OidcProvider, identity.provider_id) if projects.known_id(identity.provider_id) else None
    if provider is None or not provider.enabled:
        return "the provider is disabled or gone"
    prefix = f"{provider.issuer}|"
    if not identity.external_id.startswith(prefix) or identity.external_id == prefix:
        return "the identity names another issuer than the provider's, or no subject"
    return None


def _not_allowed(identity: Identity, rules: Rules) -> tuple[str, str] | None:
    """S13: (reason, detail) when the person does not meet the limits of the source, else None."""
    if rules.required_groups and not set(rules.required_groups) & set(identity.groups or ()):
        return NOT_ALLOWED, ("in none of the required groups" if identity.groups is not None
                             else "the source sent no groups, and one is required")
    if rules.allowed_domains:
        if not _verified(identity, rules):
            return EMAIL_NOT_VERIFIED, "no verified e-mail address to check the domain of"
        if _address(identity).rpartition("@")[2] not in rules.allowed_domains:
            return NOT_ALLOWED, "the domain of the e-mail address is not allowed"
    return None


# --- finding, linking, creating ------------------------------------------------------------------

def _find(db: Session, identity: Identity) -> User | None:
    return db.scalar(select(User).where(User.auth_source == identity.source, User.external_id == identity.external_id)
                     .execution_options(populate_existing=True))


def _locked(db: Session, user_id: int) -> User | None:
    """The account, locked until the transaction ends and read again; None when it is gone."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(User).where(User.id == user_id).values(instance_role=User.instance_role)
                   .execution_options(synchronize_session=False))
    return db.scalar(select(User).where(User.id == user_id).with_for_update(key_share=True)
                     .execution_options(populate_existing=True))


def _created_beforehand(db: Session, identity: Identity) -> User | None:
    """R5: the account an admin created to be linked through this provider, with this e-mail."""
    address = _address(identity)
    if identity.source != "oidc" or address is None:
        return None
    return db.scalar(select(User).where(User.email == address, User.auth_source == "oidc", User.external_id.is_(None),
                                        User.link_provider_id == identity.provider_id))


def _link(db: Session, waiting: User, identity: Identity, *, ip: str | None) -> User:
    """Give the account created beforehand the identity's external id (S3, R5)."""
    account = _locked(db, waiting.id)
    if account is not None and account.auth_source == "oidc" and account.external_id == identity.external_id:
        return account  # another sign-in of the person linked it meanwhile
    if account is None or account.external_id is not None or account.link_provider_id != identity.provider_id:
        raise _refuse(db, identity, EMAIL_CONFLICT, "the account created beforehand changed meanwhile", ip=ip,
                      account=account)
    if account.disabled:
        raise _refuse(db, identity, DISABLED, "the account created beforehand is disabled", ip=ip, account=account)
    try:
        with savepoint(db):
            account.external_id, account.link_provider_id = identity.external_id, None
            db.flush()
    except IntegrityError:  # a first sign-in of the same subject created an account meanwhile
        found = _find(db, identity)
        if found is None:
            raise
        return found
    audit.record(db, "user.linked_to_oidc", actor=account, target_type="user", target_id=account.id, ip=ip,
                 details={"provider_id": identity.provider_id, "external_id": identity.external_id})
    return account


def _display_name(name: str | None, address: str) -> str:
    """The source's name in one line, cut to the longest name; when it sent none that fits, the
    local part of the e-mail address."""
    cleaned = " ".join((name or "").split())[:accounts.MAX_NAME_LENGTH].strip()
    if accounts.name_problem(cleaned) is None:
        return cleaned
    return address.partition("@")[0][:accounts.MAX_NAME_LENGTH]


def _create(db: Session, identity: Identity, address: str, *, ip: str | None) -> User:
    """A new member without a password, and its personal project. Another first sign-in of the
    same person may have created theirs meanwhile: its account is the one then."""
    name = _display_name(identity.name, address)
    user = User(email=address, name=name, auth_source=identity.source, external_id=identity.external_id,
                instance_role="member")
    try:
        with savepoint(db):
            db.add(user)
            db.flush()
    except IntegrityError:
        found = _find(db, identity)
        if found is not None:
            return found
        taken = db.scalar(select(User).where(User.email == address))
        raise _refuse(db, identity, EMAIL_CONFLICT, "another account took the e-mail address meanwhile", ip=ip,
                      account=taken) from None
    details: dict[str, Any] = {"email": address, "name": name, "external_id": identity.external_id}
    if identity.provider_id is not None:
        details["provider_id"] = identity.provider_id
    audit.record(db, f"user.created_from_{identity.source}", actor=user, target_type="user", target_id=user.id,
                 details=details, ip=ip)
    projects.ensure_personal_project(db, user)
    return user


def _first_sign_in(db: Session, identity: Identity, rules: Rules, *, ip: str | None) -> User:
    """The account of a person who has none yet: the one created for them beforehand, linked, or
    a new one (S3, S12, S13)."""
    refusal, verified = _not_allowed(identity, rules), _verified(identity, rules)
    waiting = _created_beforehand(db, identity)
    if waiting is not None:
        if not verified:
            raise _refuse(db, identity, EMAIL_NOT_VERIFIED, "the e-mail address is not verified", ip=ip,
                          account=waiting)
        if refusal is not None:
            raise _refuse(db, identity, *refusal, ip=ip, account=waiting)
        return _link(db, waiting, identity, ip=ip)
    if refusal is not None:
        raise _refuse(db, identity, *refusal, ip=ip)
    if not rules.creates_accounts:
        raise _refuse(db, identity, NOT_ALLOWED, "the source creates no accounts", ip=ip)
    if not verified:
        raise _refuse(db, identity, EMAIL_NOT_VERIFIED, "no verified e-mail address", ip=ip)
    address = _address(identity)
    taken = db.scalar(select(User).where(User.email == address))
    if taken is not None:
        raise _refuse(db, identity, EMAIL_CONFLICT, "another account has the e-mail address", ip=ip, account=taken)
    return _create(db, identity, address, ip=ip)


# --- the sync -------------------------------------------------------------------------------------

def _sync_role(db: Session, user: User, identity: Identity, rules: Rules, *, ip: str | None) -> None:
    """S14: with "-> admin" rows the source decides the role, admin or member (W1: the instance
    knows no other)."""
    admin_values = {mapping.value for mapping in rules.mappings if mapping.role == "admin"}
    if not admin_values or identity.groups is None:
        return
    role = "admin" if admin_values & set(identity.groups) else "member"
    if role == user.instance_role:
        return
    old, user.instance_role = user.instance_role, role
    db.flush()
    ended = web_sessions.revoke_user_sessions(db, user.id)
    audit.record(db, "user.role_changed", actor=user, target_type="user", target_id=user.id, ip=ip,
                 details={"from": old, "to": role, "source": identity.source, "sessions_ended": ended})


def _add_member(db: Session, user_id: int, group_id: int, source: str) -> bool:
    """The membership the source gives; False when another request made one meanwhile (by hand)
    or deleted the group."""
    try:
        with savepoint(db):
            db.add(GroupMember(group_id=group_id, user_id=user_id, source=source))
            db.flush()
    except IntegrityError:
        return False
    return True


def _sync_groups(db: Session, user: User, identity: Identity, rules: Rules, *, ip: str | None) -> None:
    """S4: the memberships the mappings give, without those the source made and no longer gives;
    a manual membership stays. Under the account's lock, the member rows locked after it."""
    if identity.groups is None:
        return
    source = "ldap" if identity.source == "ldap" else f"oidc:{identity.provider_id}"
    wanted = {mapping.group_id for mapping in rules.mappings
              if mapping.group_id is not None and mapping.value in set(identity.groups)}
    current = dict(db.execute(select(GroupMember.group_id, GroupMember.source).where(GroupMember.user_id == user.id)
                              .order_by(GroupMember.group_id).with_for_update()).all())
    names = dict(db.execute(select(Group.id, Group.name).where(Group.id.in_(wanted | set(current)))).all())
    added = [group_id for group_id in sorted(wanted)
             if group_id in names and group_id not in current and _add_member(db, user.id, group_id, source)]
    removed = sorted(group_id for group_id, made_by in current.items() if made_by == source and group_id not in wanted)
    if removed:
        db.execute(delete(GroupMember).where(GroupMember.user_id == user.id, GroupMember.group_id.in_(removed),
                                             GroupMember.source == source).execution_options(synchronize_session=False))
    if added or removed:
        audit.record(db, "group.synced", actor=user, target_type="user", target_id=user.id, ip=ip, details={
            "source": source, "added": [{"id": group_id, "name": names[group_id]} for group_id in added],
            "removed": [{"id": group_id, "name": names.get(group_id, "")} for group_id in removed]})


# --- the sign-in ----------------------------------------------------------------------------------

def sign_in(db: Session, identity: Identity, rules: Rules, *, ip: str | None) -> User:
    """The account of the identity, found, linked or created, checked and synced (see the module);
    Refused when the person may not sign in. The caller starts the session and commits."""
    normalized = _normalized(identity)
    if normalized is None or len(normalized.external_id.encode("utf-8")) > MAX_EXTERNAL_ID_BYTES:
        raise _refuse(db, identity, NOT_ALLOWED, f"the external id is no DN, empty or longer than "
                      f"{MAX_EXTERNAL_ID_BYTES} bytes", ip=ip)
    identity = normalized
    problem = _source_problem(db, identity)
    if problem is not None:
        raise _refuse(db, identity, NOT_ALLOWED, problem, ip=ip)
    found = _find(db, identity) or _first_sign_in(db, identity, rules, ip=ip)
    user = _locked(db, found.id)
    if user is None:
        raise _refuse(db, identity, NOT_ALLOWED, "the account was deleted meanwhile", ip=ip)
    if user.disabled:
        raise _refuse(db, identity, DISABLED, "the account is disabled", ip=ip, account=user, signed_in=True)
    refusal = _not_allowed(identity, rules)
    if refusal is not None:
        raise _refuse(db, identity, *refusal, ip=ip, account=user, signed_in=True)
    _sync_role(db, user, identity, rules, ip=ip)
    _sync_groups(db, user, identity, rules, ip=ip)
    user.last_login_at = utcnow()
    db.flush()
    details: dict[str, Any] = {"source": identity.source}
    if identity.provider_id is not None:
        details["provider_id"] = identity.provider_id
    audit.record(db, "user.login", actor=user, details=details, ip=ip)
    return user
