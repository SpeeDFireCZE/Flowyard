# SPDX-License-Identifier: AGPL-3.0-or-later
"""User management: what the admins of the instance do to accounts (design of users and API keys,
R1-R3; design of admins and the API log, P2; design of roles and workflow permissions, W1).
Settings, the API and manage.py all call this module.

- R1 (W1): only an admin of the instance manages accounts (roles.Forbidden with ACCOUNT_FORBIDDEN
  for anybody else); the instance knows admins and members only, and every admin may do the same
  to any account, another admin's too. Nobody disables, deletes or signs out themselves, and
  one's own password changes only in My account.
- R2 (W1): the instance always keeps an active local admin with a password (an admin from LDAP or
  OpenID Connect may be one, but does not count: when the directory is down, somebody must still
  sign in). A change that would take away the last one is Invalid with LAST_LOCAL_ADMIN ("role"
  for a role change, None for a disable or delete).
- R3: a new role, a disable, a delete and a password set here end the account's sessions.
- P2 (it replaced R14's take-over): disabling or deleting the last active direct owner of team
  projects leaves them without an active owner; nobody becomes their member. The admins of
  the instance manage every project anyway and appoint an owner in its Members. The
  answer and the audit name those projects. A deleted user's personal project stays, with
  owner_user_id NULL.
- S14 (design of sign-in through LDAP and OpenID Connect): set_role refuses a role the account's
  source decides (roles.Forbidden with ROLE_FROM_SOURCE), and actions() offers none. M17:
  create_oidc_account() makes an OpenID Connect account beforehand, for its first sign-in to link.
- R16: the directory (directory()) gives anybody the id and name of every active account, for
  choosing members; the e-mail, role, state and source (and the disabled accounts) only an admin
  of the instance, and each user for their own account.

Two requests at once: a change that may take an admin away (role, disable, delete) first locks the
account, the actor and every active admin of the instance, ORDER BY id (on SQLite a no-op UPDATE
takes the database's write lock, as db.lock_row does), and reads them again. So the second of two
requests sees what the first wrote. The accounts are
locked FOR NO KEY UPDATE: a row that refers to them meanwhile (a member added, a workflow saved, the
session of a sign-in) only needs FOR KEY SHARE and does not wait.

manage.py acts as SYSTEM: an admin that is no account. R1 does not limit it, R2 does; its audit
events name "manage.py". Every change records its audit event in the caller's transaction; a change to the same
records nothing."""
# Adapted from the prototype (spike/flowyard_spike/users.py, same author): every active admin
# locked in id order before they are counted, and the changes that end the sessions.
from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy import delete as delete_rows
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from . import accounts, api_keys, audit, authors, projects, web_sessions
from .db import savepoint
from .i18n_keys import N_
from .models import (ADMIN_ROLES, API_KEY_OVERRIDES, INSTANCE_ROLES, DirectoryGone, OidcProvider, PasswordLink, Project,
                     ProjectMember, User)
from .principals import Viewer, user_id_of
from .projects import FieldProblem, Invalid, NotFound
from .roles import Forbidden
from .text_keys import fold

LAST_LOCAL_ADMIN = N_("The instance must keep at least one active local admin with a password.")
EMAIL_TAKEN = N_("A user with this email address exists already.")
NO_PASSWORD_HERE = N_("This account signs in through its directory and has no password here.")
ROLE_UNKNOWN = N_("Choose one of the roles.")
OPTION_UNKNOWN = N_("Choose one of the options.")
# The sentence of every refusal here (roles.Forbidden): the role in a project has nothing to do with it.
ACCOUNT_FORBIDDEN = N_("You can't change this account.")
# An exception for API keys of its own for an account from a directory (roles.Forbidden): it may
# not have such keys at all (api_keys.may_own_keys), so there is nothing to allow or deny yet.
DIRECTORY_KEYS = N_("Accounts from a directory can't have API keys of their own yet.")
# A change of the role of an account whose directory or provider decides it (roles.Forbidden).
ROLE_FROM_SOURCE = N_("The directory decides this account's role.")

# An admin who is at least active, and one who counts for the instance's last admin (R2).
_ACTIVE_ADMIN = and_(User.instance_role.in_(ADMIN_ROLES), User.disabled.is_(False))
_KEEPS_THE_INSTANCE = and_(_ACTIVE_ADMIN, User.auth_source == "local", User.password_hash.is_not(None))


@dataclasses.dataclass(frozen=True)
class SystemActor:
    """manage.py: an admin of the instance that is no account (R1 does not limit it, R2 does)."""

    audit_email: str = "manage.py"


SYSTEM = SystemActor()
Actor = User | SystemActor


@dataclasses.dataclass(frozen=True)
class UserRow:
    """One account in the list of Settings and of manage.py users."""

    id: int
    name: str
    email: str
    instance_role: str
    auth_source: str
    disabled: bool
    last_login_at: datetime | None
    api_keys_override: str | None
    directory_gone: bool = False  # gone from LDAP, disabled by the daily check (plan 47)


@dataclasses.dataclass(frozen=True)
class Person:
    """An account as the directory shows it to anybody (R16): its id and name, nothing more."""

    id: int
    name: str


@dataclasses.dataclass(frozen=True)
class Change:
    """What a change did: whether it changed anything, how many sessions of the account it ended
    and, for a disable or delete, the names of the team projects it left without an active owner
    (P2: nobody takes them over; an admin of the instance appoints one in Members)."""

    changed: bool
    sessions_ended: int = 0
    left_without_owner: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class DeleteReport(Change):
    """What delete did (always a change)."""


@dataclasses.dataclass(frozen=True)
class Actions:
    """What an admin of the instance may do to one account, so that Settings offers only
    that (R1, R2, S11); the changes check it again. `roles`: the roles it may give (none: no change
    of the role; role_from_source: as its source decides it, S14). `api_keys_override` is True for
    an account from a directory too: its dialog shows the exception locked (set_api_keys_override)."""

    roles: tuple[str, ...] = ()
    role_from_source: bool = False
    password: bool = False
    disable: bool = False
    enable: bool = False
    delete: bool = False
    api_keys_override: bool = False
    invite: bool = False  # a local account without a password yet: Send the invitation again (3. 12.)


# --- who may do what (R1) ---------------------------------------------------------------------

def _require_admin(actor: Actor) -> None:
    """Only an admin of the instance manages accounts."""
    if isinstance(actor, User) and (actor.instance_role not in ADMIN_ROLES or actor.disabled):
        raise Forbidden(ACCOUNT_FORBIDDEN)


def _check_may_manage(actor: Actor, target: User, *, not_oneself: bool) -> None:
    """R1: an admin, and (not_oneself) not on oneself."""
    _require_admin(actor)
    if isinstance(actor, SystemActor):
        return
    if not_oneself and actor.id == target.id:
        raise Forbidden(ACCOUNT_FORBIDDEN)


def _check_role_change(actor: Actor, target: User, role: str) -> None:
    _check_may_manage(actor, target, not_oneself=False)
    if role not in INSTANCE_ROLES:
        raise Invalid([FieldProblem("role", ROLE_UNKNOWN)])


def _target(db: Session, user_id: int) -> User:
    """The account, read afresh; NotFound for any other id."""
    user = None
    if projects.known_id(user_id):
        user = db.scalar(select(User).where(User.id == user_id).execution_options(populate_existing=True))
    if user is None:
        raise NotFound()
    return user


def _record(db: Session, action: str, actor: Actor, *, target_id: int, target_type: str = "user",
            details: dict[str, Any] | None = None, ip: str | None = None) -> None:
    if isinstance(actor, SystemActor):
        audit.record(db, action, actor_email=actor.audit_email, target_type=target_type, target_id=target_id,
                     details=details, ip=ip)
    else:
        audit.record(db, action, actor=actor, target_type=target_type, target_id=target_id, details=details, ip=ip)


# --- locks and the last admins (R2), projects left without an owner (P2) --------------------------------------------------------------

def _lock_users(db: Session, user_ids: Iterable[int]) -> None:
    """Lock these accounts and every active admin of the instance, ORDER BY id, until the
    transaction ends. PostgreSQL: SELECT ... FOR NO KEY UPDATE. SQLite: its SELECTs lock nothing
    (see db.lock_row), so a no-op UPDATE of the rows first takes the database's write lock."""
    rows = or_(User.id.in_(list(user_ids)), _ACTIVE_ADMIN)
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(User).where(rows).values(instance_role=User.instance_role)
                   .execution_options(synchronize_session=False))
    db.execute(select(User.id).where(rows).order_by(User.id).with_for_update(key_share=True))


def _locked(db: Session, actor: Actor, target_id: int) -> tuple[Actor, User]:
    """The actor and the account, locked with every active owner and read again: the second of two
    requests decides on what the first wrote (Forbidden when the actor is no admin any more)."""
    _lock_users(db, [target_id] + ([actor.id] if isinstance(actor, User) else []))
    target = _target(db, target_id)
    if isinstance(actor, User):
        fresh = db.scalar(select(User).where(User.id == actor.id).execution_options(populate_existing=True))
        if fresh is None:
            raise Forbidden(ACCOUNT_FORBIDDEN)
        actor = fresh
    return actor, target


def _keepers(db: Session) -> set[int]:
    """The ids of the accounts that count for the instance's last admin (R2)."""
    return set(db.scalars(select(User.id).where(_KEEPS_THE_INSTANCE)))


def _keep_a_local_admin(db: Session, target: User, *, field: str | None) -> None:
    """R2, under _lock_users: Invalid when the account is the instance's last active local admin
    with a password."""
    if _keepers(db) == {target.id}:
        raise Invalid([FieldProblem(field, LAST_LOCAL_ADMIN)])


def _left_without_owner(db: Session, user_id: int) -> list[Project]:
    """The team projects in which the user is a direct owner and no other active person is, by name.
    Owners through a group and disabled owners do not keep a project (R6)."""
    other, person = aliased(ProjectMember), aliased(User)
    another_owner = exists(select(other.id).join(person, person.id == other.user_id).where(
        other.project_id == Project.id, other.role == "owner", other.user_id != user_id, person.disabled.is_(False)))
    owned = select(ProjectMember.project_id).where(ProjectMember.user_id == user_id, ProjectMember.role == "owner")
    found = db.scalars(select(Project).where(Project.kind == "team", Project.deleted_at.is_(None), Project.id.in_(owned),
                                             ~another_owner))
    return sorted(found, key=lambda project: (project.name_key, project.name, project.id))


# --- the list -------------------------------------------------------------------------------------

def user_row(user: User) -> UserRow:
    """The account as the lists of the admins show it."""
    return UserRow(user.id, user.name, user.email, user.instance_role, user.auth_source, user.disabled,
                   user.last_login_at, user.api_keys_override)


def _by_name(rows: Iterable[UserRow | Person]) -> list[UserRow | Person]:
    """By the folded name (in Python: the names sort differently on the two databases)."""
    return sorted(rows, key=lambda row: (fold(row.name), row.name, row.id))


def list_users(db: Session, actor: Actor) -> list[UserRow]:
    """Every account, by the folded name."""
    _require_admin(actor)
    return _by_name(user_row(user) for user in db.scalars(select(User)))


def get_user(db: Session, actor: Actor, user_id: int) -> UserRow:
    """One account for an admin of the instance (roles.Forbidden for anybody else, before
    the id is looked up); NotFound for an unknown id."""
    _require_admin(actor)
    return user_row(_target(db, user_id))


def directory(db: Session, viewer: Viewer) -> list[UserRow | Person]:
    """Every account by the folded name, for choosing members (R16): an admin of the
    instance reads every detail, anybody else (a service key too) only the id and name of the
    others and every detail of their own account. For them a disabled account does not exist, so
    the list does not tell its state either."""
    admin = isinstance(viewer, User) and viewer.instance_role in ADMIN_ROLES and not viewer.disabled
    own = user_id_of(viewer)
    found = db.scalars(select(User) if admin else select(User).where(User.disabled.is_(False)))
    return _by_name(user_row(user) if admin or user.id == own else Person(user.id, user.name) for user in found)


def projects_left_without_owner(db: Session, actor: Actor, user_id: int) -> list[Project]:
    """The team projects a disable or delete of the account would leave without an active owner
    (P2), for the question before it."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=True)
    return [] if target.disabled else _left_without_owner(db, target.id)


def _actions_for(actor: User, target: User, keepers: set[int], from_source: bool) -> Actions:
    oneself, last = actor.id == target.id, keepers == {target.id}
    local = target.auth_source == "local"
    roles = () if last or from_source else INSTANCE_ROLES
    return Actions(roles=roles, role_from_source=from_source, password=local and not oneself,
                   disable=not (oneself or last or target.disabled), enable=target.disabled,
                   delete=not (oneself or last), api_keys_override=True,
                   invite=local and target.password_hash is None and not target.disabled)


def actions(db: Session, actor: User) -> dict[int, Actions]:
    """{account id: what the actor may do to it}, for an admin of the instance."""
    from .auth import external  # flowyard.auth.settings imports this module

    _require_admin(actor)
    keepers = _keepers(db)
    users = db.scalars(select(User)).all()
    from_source = external.accounts_with_managed_roles(db, users)
    return {user.id: _actions_for(actor, user, keepers, user.id in from_source) for user in users}


# --- a new account --------------------------------------------------------------------------------

def _email_taken(db: Session, address: str) -> bool:
    return db.scalar(select(exists().where(User.email == address)))


def _account_problem(field: str, problem: str | None, **values: int) -> list[FieldProblem]:
    """The problem a check of accounts gave, with the values of the placeholders it has."""
    if problem is None:
        return []
    return [FieldProblem(field, problem, {name: value for name, value in values.items() if f"{{{name}}}" in problem})]


def _password_problems(password: str) -> list[FieldProblem]:
    return _account_problem("password", accounts.password_problem(password), min=accounts.MIN_PASSWORD_LENGTH)


def _new_account(db: Session, name: str, email: str) -> tuple[str, str, list[FieldProblem]]:
    """The name and address of a new account as stored, and their problems (a taken address too)."""
    name, address = name.strip(), accounts.normalize_email(email)
    problems = _account_problem("name", accounts.name_problem(name), max=accounts.MAX_NAME_LENGTH)
    email_problems = _account_problem("email", accounts.email_problem(email))
    if not email_problems and _email_taken(db, address):
        email_problems = [FieldProblem("email", EMAIL_TAKEN)]
    return name, address, problems + email_problems


def _provider_exists(db: Session, provider_id: int) -> bool:
    return projects.known_id(provider_id) and db.scalar(select(OidcProvider.id).where(OidcProvider.id == provider_id)) \
        is not None


def _insert(db: Session, actor: Actor, user: User, details: dict[str, Any], ip: str | None) -> User:
    """Add the new account, its audit event and its personal project. Another request may have
    taken the address meanwhile (the unique key says so), or deleted the provider."""
    try:
        with savepoint(db):
            db.add(user)
            db.flush()
    except IntegrityError:
        if user.link_provider_id is not None and not _provider_exists(db, user.link_provider_id):
            raise Invalid([FieldProblem("provider_id", OPTION_UNKNOWN)]) from None
        raise Invalid([FieldProblem("email", EMAIL_TAKEN)]) from None
    _record(db, "user.created", actor, target_id=user.id, ip=ip,
            details={"email": user.email, "name": user.name, "role": user.instance_role, "via": "admin", **details})
    projects.ensure_personal_project(db, user)
    return user


def create(db: Session, actor: Actor, *, name: str, email: str, role: str, password: str,
           ip: str | None = None, invited: bool = False) -> User:
    """A new local account with a first password, and its personal project (R1); `invited`: without a password,
    which the person sets from an invitation (flowyard.password_links)."""
    _require_admin(actor)
    name, address, problems = _new_account(db, name, email)
    if role not in INSTANCE_ROLES:
        problems.append(FieldProblem("role", ROLE_UNKNOWN))
    if not invited:
        problems += _password_problems(password)
    if problems:
        raise Invalid(problems)
    return _insert(db, actor, User(email=address, name=name,
                                   password_hash=None if invited else accounts.hash_password(password),
                                   instance_role=role, auth_source="local"), {"invited": True} if invited else {}, ip)


def create_oidc_account(db: Session, actor: Actor, *, email: str, name: str, provider_id: int,
                        ip: str | None = None) -> User:
    """An OpenID Connect account made beforehand (M17): a member without a password, which its first
    sign-in through that provider with a verified e-mail equal to this one links (auth.external)."""
    _require_admin(actor)
    name, address, problems = _new_account(db, name, email)
    if not _provider_exists(db, provider_id):
        problems.append(FieldProblem("provider_id", OPTION_UNKNOWN))
    if problems:
        raise Invalid(problems)
    user = User(email=address, name=name, instance_role="member", auth_source="oidc", link_provider_id=provider_id)
    return _insert(db, actor, user, {"source": "oidc", "provider_id": provider_id}, ip)


# --- changes --------------------------------------------------------------------------------------

def set_role(db: Session, actor: Actor, user_id: int, role: str, *, ip: str | None = None) -> Change:
    """Give the account another role of the instance; ends its sessions (R3)."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_role_change(actor, target, role)
    if target.instance_role == role:
        return Change(False)
    from .auth import external  # flowyard.auth.settings imports this module

    if external.role_managed_by_source(db, target):
        raise Forbidden(ROLE_FROM_SOURCE)
    actor, target = _locked(db, actor, target.id)
    _check_role_change(actor, target, role)
    if target.instance_role == role:  # another request did it meanwhile
        return Change(False)
    if role not in ADMIN_ROLES:
        _keep_a_local_admin(db, target, field="role")
    old, target.instance_role = target.instance_role, role
    db.flush()
    ended = web_sessions.revoke_user_sessions(db, target.id)
    _record(db, "user.role_changed", actor, target_id=target.id, ip=ip,
            details={"from": old, "to": role, "sessions_ended": ended})
    return Change(True, ended)


def disable(db: Session, actor: Actor, user_id: int, *, ip: str | None = None) -> Change:
    """Disable the account: its sessions end (R3), its keys stop working (they read the account at
    every request), and the team projects it was the last active owner of stay without one (P2)."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=True)
    if target.disabled:
        return Change(False)
    actor, target = _locked(db, actor, target.id)
    _check_may_manage(actor, target, not_oneself=True)
    if target.disabled:
        return Change(False)
    _keep_a_local_admin(db, target, field=None)
    left = [project.name for project in _left_without_owner(db, target.id)]
    target.disabled = True
    db.execute(delete_rows(PasswordLink).where(PasswordLink.user_id == target.id))  # review of 3. 12., 3
    db.flush()
    ended = web_sessions.revoke_user_sessions(db, target.id)
    _record(db, "user.disabled", actor, target_id=target.id, ip=ip,
            details={"sessions_ended": ended, "projects_left_without_owner": left})
    return Change(True, ended, left)


def enable(db: Session, actor: Actor, user_id: int, *, ip: str | None = None) -> Change:
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=False)
    if not target.disabled:
        return Change(False)
    with projects.not_found_if_gone(db, (User, target.id)):
        target.disabled = False
        # enabled again: no longer marked gone from LDAP (review of the night)
        db.execute(delete_rows(DirectoryGone).where(DirectoryGone.user_id == target.id))
        db.flush()
    _record(db, "user.enabled", actor, target_id=target.id, ip=ip)
    return Change(True)


def set_password(db: Session, actor: Actor, user_id: int, password: str, *, ip: str | None = None) -> Change:
    """A new password for a local account of somebody else (one's own: My account); ends its
    sessions (R3)."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=True)
    if target.auth_source != "local":
        raise Invalid([FieldProblem("password", NO_PASSWORD_HERE)])
    problems = _password_problems(password)
    if problems:
        raise Invalid(problems)
    with projects.not_found_if_gone(db, (User, target.id)):
        target.password_hash = accounts.hash_password(password)
        db.flush()
    from . import password_links  # it imports this module's neighbours

    password_links.forget_links(db, target.id)  # an invitation or reset link no longer sets it (review of 3. 12., 3)
    ended = web_sessions.revoke_user_sessions(db, target.id)
    keys = api_keys.revoke_own_keys(db, target.id)  # a key made with a stolen session goes too (audit of 5. 12., I1)
    _record(db, "user.password_set_by_admin", actor, target_id=target.id, ip=ip,
            details={"sessions_ended": ended, **({"api_access_ended": keys} if keys else {})})
    return Change(True, ended)


def set_api_keys_override(db: Session, actor: Actor, user_id: int, value: Literal["allow", "deny"] | None, *,
                          ip: str | None = None) -> Change:
    """The account's exception for API keys of its own: allow, deny, or None (as its groups say).
    An account from a directory gets none (roles.Forbidden with DIRECTORY_KEYS); None, which
    clears one, it may still get."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=False)
    if value is not None and target.auth_source != "local":
        raise Forbidden(DIRECTORY_KEYS)
    if value is not None and value not in API_KEY_OVERRIDES:
        raise Invalid([FieldProblem("api_keys_override", OPTION_UNKNOWN)])
    old = target.api_keys_override
    if old == value:
        return Change(False)
    with projects.not_found_if_gone(db, (User, target.id)):
        target.api_keys_override = value
        db.flush()
    _record(db, "user.api_keys_override_changed", actor, target_id=target.id, ip=ip,
            details={"from": old, "to": value})
    return Change(True)


def revoke_sessions(db: Session, actor: Actor, user_id: int, *, ip: str | None = None) -> Change:
    """Sign the account out everywhere (one's own sessions: My account)."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=True)
    ended = web_sessions.revoke_user_sessions(db, target.id)
    keys = api_keys.revoke_own_keys(db, target.id)  # signed out everywhere: its own keys too (audit of 5. 12., I1)
    if not ended and not keys:
        return Change(False)
    _record(db, "user.sessions_revoked", actor, target_id=target.id, ip=ip,
            details={"sessions_ended": ended, **({"api_access_ended": keys} if keys else {})})
    return Change(True, ended)


def delete(db: Session, actor: Actor, user_id: int, *, ip: str | None = None) -> DeleteReport:
    """Delete the account. Its sessions, keys of its own and memberships go with it, so the team
    projects it was the last active owner of stay without one (P2); its personal project stays
    without an owner (owner_user_id NULL), and so do the workflows it wrote."""
    _require_admin(actor)
    target = _target(db, user_id)
    _check_may_manage(actor, target, not_oneself=True)
    actor, target = _locked(db, actor, target.id)
    _check_may_manage(actor, target, not_oneself=True)
    _keep_a_local_admin(db, target, field=None)
    # A disabled owner keeps no project: its disable left them already (one rule with the dialog).
    left = [] if target.disabled else [project.name for project in _left_without_owner(db, target.id)]
    ended = web_sessions.revoke_user_sessions(db, target.id)
    details = {"email": target.email, "name": target.name, "role": target.instance_role,
               "projects_left_without_owner": left}
    from .runs import approvals, failure_actions  # they read the workflows

    failure_actions.forget(db, user_id=target.id)  # no action is chosen by a new account with its id (SQLite)
    approvals.forget(db, user_id=target.id)  # nor is it asked to approve (security audit of 12. 12.)
    authors.keep_roles(db, target)  # its versions go on running for their projects, in its role there (plan 82)
    personal = db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == target.id))
    # A statement, not db.delete(): the database removes what refers to the account (ON DELETE).
    if not db.execute(delete_rows(User).where(User.id == target.id)).rowcount:
        raise NotFound()
    if personal is not None:  # empty, it goes to the trash; with workflows, it stays for them to be moved
        projects.trash_if_left_empty(db, personal, user_id_of(actor), ip=ip)
    _record(db, "user.deleted", actor, target_id=user_id, ip=ip, details=details)
    return DeleteReport(True, ended, left)
