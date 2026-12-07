# SPDX-License-Identifier: AGPL-3.0-or-later
"""API keys (design of users and API keys, R7, R8, R12, R13): personal keys, which belong to a
user and read exactly what that user may at the time of each request, and service keys, which
belong to the instance and read the team projects within their scopes. Keys only read (R11): who
makes, changes or revokes a key is always a signed-in user.

A key is "fy_" + secrets.token_urlsafe(32): 256 random bits, so its SHA-256 is enough to find it
(nothing to guess, unlike a password, and a slow hash would slow every request). The database keeps
only that hash and the first PREVIEW_LENGTH characters after the prefix, to tell keys apart; the
whole key is returned once, by the call that makes it.

Who may do what:
- a key of one's own: a local account that may have keys (may_own_keys: an admin of the
  instance always, else the account's exception "allow" or "deny", else one of its groups), up to
  own_limit() active ones; the owner revokes it;
- the admins of the instance make service keys, list every key, disable, enable and
  revoke any key and choose the scopes of service keys (R1; W1: of any account).
Every change records its audit event; a change to the same records nothing.

Errors as in flowyard.projects: NotFound for a key that does not exist (or not for this user),
roles.Forbidden for what the user may not do, Invalid with the problems by field."""
# Adapted from Jellyscope (jellyscope/api.py: create_token, create_own_token, key_permissions and
# _mark_use; same author): the format and the hash, the limit counted with the new row, broken
# stored rights that never mean everything, and the last use written at most once a minute.
from __future__ import annotations

import dataclasses
import hashlib
import secrets
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.orm import Session

from . import audit, instance_settings, key_selection
from .i18n_keys import N_
from .models import (ADMIN_ROLES, ALL_SCOPES, API_SCOPES, MAX_API_KEY_NAME, ApiKey, Group, GroupMember, User,
                     utcnow)
from .principals import KeyLimit
from .projects import FieldProblem, Invalid, NotFound, known_id
from .roles import Forbidden
from .text_keys import has_control_characters

PREFIX = "fy_"
PREVIEW_LENGTH = 6
# How often the last use is written: a dashboard asks every few seconds, and "is this key still in
# use?" needs no more than the minute.
USE_INTERVAL = timedelta(minutes=1)

NAME_MISSING = N_("Enter a name.#of an API key")
NAME_TOO_LONG = N_("The name can have at most {max} characters.#of an API key")
NAME_NOT_ALLOWED = N_("The name contains characters that are not allowed.#of an API key")
SCOPES_MISSING = N_("Choose at least one area.")
SCOPES_UNKNOWN = N_("Choose everything, or areas from the list.")
PERSONAL_HAS_NO_SCOPES = N_("A key of one's own reads what its owner may; it has no areas of its own.")
OWN_KEY_LIMIT = N_("You have as many API keys of your own as an account may have (limit: {max}). Revoke one "
                   "first.")
OWN_KEYS_FORBIDDEN = N_("Your account may not have API keys of its own.")
KEYS_FORBIDDEN = N_("Only the admins of the instance manage its API keys.")
KEY_OF_ANOTHER = N_("Only its owner changes what a key of one's own reads.")


@dataclasses.dataclass(frozen=True)
class KeyRow:
    """A key as the lists show it, never its hash. `preview` is the prefix and the first characters
    ("fy_Ab3dE9"); `scopes` is None for a personal key that reads everything its owner may, else ("*",)
    or the read scopes; `owner_id` and `owner_name` are None for a service key."""

    id: int
    kind: str
    name: str
    preview: str
    scopes: tuple[str, ...] | None
    owner_id: int | None
    owner_name: str | None
    created_by: int | None
    disabled: bool
    created_at: datetime
    last_used_at: datetime | None
    limited: bool = False  # limited to a selection of projects and workflows (key_selection)


def fingerprint(token: str) -> str:
    """The SHA-256 of a key, as api_keys.token_hash stores it."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


# --- scopes ----------------------------------------------------------------------------------------

def scopes_of(key: ApiKey) -> frozenset[str]:
    """What the key may read: the stored scopes; a personal key without any reads everything (its
    owner's rights decide, as every personal key did before K1). Stored scopes broken by hand never
    mean everything: only exactly ["*"] does, and of anything else only the known read scopes count."""
    stored = key.scopes
    if key.kind == "personal" and not stored:
        return frozenset({ALL_SCOPES})
    if not isinstance(stored, list):
        return frozenset()
    if stored == [ALL_SCOPES]:
        return frozenset({ALL_SCOPES})
    return frozenset(scope for scope in stored if isinstance(scope, str) and scope in API_SCOPES)


def grants(scopes: frozenset[str], scope: str) -> bool:
    """Whether a key with `scopes` may read what `scope` names."""
    return ALL_SCOPES in scopes or scope in scopes


def _scopes_problems(scopes: list[str]) -> tuple[list[str], list[FieldProblem]]:
    """The scopes as they are stored (["*"], or the chosen ones once each in the order of API_SCOPES)
    and their problem for the field "scopes"."""
    if not scopes:
        return [], [FieldProblem("scopes", SCOPES_MISSING)]
    if scopes == [ALL_SCOPES]:
        return [ALL_SCOPES], []
    if any(scope not in API_SCOPES for scope in scopes):
        return [], [FieldProblem("scopes", SCOPES_UNKNOWN)]
    return [scope for scope in API_SCOPES if scope in scopes], []


def _name_problems(name: str) -> list[FieldProblem]:
    """The problem of a key's name (already stripped): 1 to 60 printable characters."""
    if not name:
        return [FieldProblem("name", NAME_MISSING)]
    if len(name) > MAX_API_KEY_NAME:
        return [FieldProblem("name", NAME_TOO_LONG, {"max": MAX_API_KEY_NAME})]
    if has_control_characters(name) or not name.isprintable():
        return [FieldProblem("name", NAME_NOT_ALLOWED)]
    return []


# --- who may --------------------------------------------------------------------------------------

def _is_admin(actor: User) -> bool:
    return actor.instance_role in ADMIN_ROLES and not actor.disabled


def _require_admin(actor: User) -> None:
    if not _is_admin(actor):
        raise Forbidden(KEYS_FORBIDDEN)


def may_own_keys(db: Session, user: User) -> bool:
    """R8: whether the account may have API keys of its own, read again at every request (R13). A
    disabled account may not, nor (for now) one from LDAP or OIDC: its key would outlive its removal
    from the directory until a periodic sync exists. An admin always may; anybody else by
    their exception, else when one of their groups may."""
    if user.disabled or user.auth_source != "local":
        return False
    if user.instance_role in ADMIN_ROLES:
        return True
    if not instance_settings.local_sign_in_enabled(db):  # a local member cannot sign in: nor does its key (audit of
        return False                                      # 5. 12., I1); the admins still sign in at /login?local=1
    if user.api_keys_override is not None:
        return user.api_keys_override == "allow"
    return bool(db.scalar(select(exists().where(GroupMember.user_id == user.id, GroupMember.group_id == Group.id,
                                                Group.may_have_api_keys.is_(True)))))


def own_limit(db: Session) -> int:
    """At most this many active keys of one's own per account; 0: no limit."""
    return instance_settings.api_own_key_limit(db)


# --- reading -----------------------------------------------------------------------------------------

def _row(key: ApiKey, owner: User | None) -> KeyRow:
    stored = tuple(key.scopes) if isinstance(key.scopes, list) else ()
    return KeyRow(id=key.id, kind=key.kind, name=key.name, preview=PREFIX + key.preview,
                  scopes=(stored or None) if key.kind == "personal" else stored,
                  owner_id=key.user_id, owner_name=owner.name if owner is not None else None,
                  created_by=key.created_by, disabled=key.disabled_at is not None, created_at=key.created_at,
                  last_used_at=key.last_used_at, limited=bool(key.limited))


def _rows(db: Session, *conditions) -> list[KeyRow]:
    """The keys with their owners, the newest first."""
    found = db.execute(select(ApiKey, User).outerjoin(User, User.id == ApiKey.user_id).where(*conditions)
                       .order_by(ApiKey.id.desc()))
    return [_row(key, owner) for key, owner in found]


def list_all(db: Session, actor: User) -> list[KeyRow]:
    """Every key, service and personal, for the admins (also those that stopped working
    because their owner may not have keys any more, R13)."""
    _require_admin(actor)
    return _rows(db)


def list_own(db: Session, user: User) -> list[KeyRow]:
    """The user's own keys (whether or not they may have keys now)."""
    return _rows(db, ApiKey.kind == "personal", ApiKey.user_id == user.id)


def _owner_of(db: Session, key: ApiKey) -> User | None:
    return db.get(User, key.user_id) if key.user_id is not None else None


def describe(db: Session, key: ApiKey) -> KeyRow:
    """A key the caller has in hand (one just made) as the lists show it."""
    return _row(key, _owner_of(db, key))


def _find(db: Session, key_id: int) -> tuple[ApiKey, User | None]:
    key = db.get(ApiKey, key_id) if known_id(key_id) else None
    if key is None:
        raise NotFound()
    return key, _owner_of(db, key)


def get(db: Session, actor: User, key_id: int) -> KeyRow:
    """One key, for an admin (checked before the key is looked up)."""
    _require_admin(actor)
    return _row(*_find(db, key_id))


def get_own(db: Session, user: User, key_id: int) -> KeyRow:
    """One key of the user's own; NotFound for any other (another one's key is no key of theirs)."""
    key, owner = _find(db, key_id)
    if key.kind != "personal" or key.user_id != user.id:
        raise NotFound()
    return _row(key, owner)


# --- making keys ---------------------------------------------------------------------------------

def _insert(db: Session, actor: User, *, kind: str, owner_id: int | None, name: str, scopes: list[str],
            selection: tuple[list[int], list[int]], ip: str | None) -> tuple[ApiKey, str]:
    token = _new_token()
    key = ApiKey(kind=kind, user_id=owner_id, created_by=actor.id, name=name, token_hash=fingerprint(token),
                 preview=token[len(PREFIX):len(PREFIX) + PREVIEW_LENGTH], scopes=scopes)
    db.add(key)
    db.flush()
    key_selection.store(db, key, *selection)
    details: dict[str, object] = {"name": name, "kind": kind}
    if kind == "service" or scopes:
        details["scopes"] = list(scopes)
    if key.limited:
        details["projects"], details["workflows"] = selection
    audit.record(db, "api_key.created", actor=actor, target_type="api_key", target_id=key.id, details=details, ip=ip)
    return key, token


def _rights(db: Session, actor: User, kind: str, scopes: list[str] | None, project_ids: Iterable[object],
            workflow_ids: Iterable[object]) -> tuple[list[str], tuple[list[int], list[int]], list[FieldProblem]]:
    """The scopes to store (a personal key: None or [] for everything), the selection and their
    problems (K1, K4)."""
    # A personal key with no areas given reads everything; "only selected" needs at least one area (M1).
    stored, problems = ([], []) if kind == "personal" and scopes is None else _scopes_problems(list(scopes or []))
    chosen_projects, chosen_workflows, selection_problems = key_selection.checked(db, actor, kind, project_ids,
                                                                                  workflow_ids)
    return stored, (chosen_projects, chosen_workflows), problems + selection_problems


def _lock_owner(db: Session, user_id: int) -> User | None:
    """Lock the account until the transaction ends and read it again, so two requests count its keys
    one after the other. PostgreSQL: SELECT ... FOR NO KEY UPDATE (the new key's foreign key takes
    only KEY SHARE). SQLite: its SELECTs lock nothing (see db.lock_row), so a no-op UPDATE first
    takes the database's write lock."""
    if db.get_bind().dialect.name == "sqlite":
        db.execute(update(User).where(User.id == user_id).values(instance_role=User.instance_role)
                   .execution_options(synchronize_session=False))
    return db.scalar(select(User).where(User.id == user_id).with_for_update(key_share=True)
                     .execution_options(populate_existing=True))


def _active_own_keys(db: Session, user_id: int) -> int:
    return db.scalar(select(func.count()).select_from(ApiKey).where(
        ApiKey.kind == "personal", ApiKey.user_id == user_id, ApiKey.disabled_at.is_(None)))


def create_personal(db: Session, user: User, *, name: str, scopes: list[str] | None = None,
                    project_ids: Iterable[object] = (), workflow_ids: Iterable[object] = (),
                    ip: str | None = None) -> tuple[ApiKey, str]:
    """A key of the user's own; returns it with the whole key, which nobody learns again. It reads
    with its owner's rights, within `scopes` (None: everything) and, when any is chosen, only the
    chosen projects and workflows of the user's lists (K1, K3, K4). Forbidden when the account may
    not have keys, Invalid for its name, its rights, or when it holds the limit of active keys
    already (counted under the account's lock, so two requests at once keep it)."""
    name = name.strip()
    fresh = _lock_owner(db, user.id)
    if fresh is None or not may_own_keys(db, fresh):
        raise Forbidden(OWN_KEYS_FORBIDDEN)
    stored, selection, problems = _rights(db, fresh, "personal", scopes, project_ids, workflow_ids)
    problems = _name_problems(name) + problems
    if problems:
        raise Invalid(problems)
    limit = own_limit(db)
    if limit and _active_own_keys(db, fresh.id) >= limit:
        raise Invalid([FieldProblem(None, OWN_KEY_LIMIT, {"max": limit})])
    return _insert(db, fresh, kind="personal", owner_id=fresh.id, name=name, scopes=stored, selection=selection,
                   ip=ip)


def create_service(db: Session, actor: User, *, name: str, scopes: list[str], project_ids: Iterable[object] = (),
                   workflow_ids: Iterable[object] = (), ip: str | None = None) -> tuple[ApiKey, str]:
    """A key of the instance (an admin makes it) that reads `scopes`: ["*"] for everything,
    those added later included, or some of API_SCOPES; and, when any is chosen, only the chosen team
    projects and workflows (K1, K4). Returns it with the whole key."""
    _require_admin(actor)
    name = name.strip()
    stored, selection, problems = _rights(db, actor, "service", scopes, project_ids, workflow_ids)
    problems = _name_problems(name) + problems
    if problems:
        raise Invalid(problems)
    return _insert(db, actor, kind="service", owner_id=None, name=name, scopes=stored, selection=selection, ip=ip)


# --- changing keys ---------------------------------------------------------------------------------

def _record(db: Session, action: str, actor: User, key: ApiKey, ip: str | None,
            details: dict[str, object] | None = None) -> None:
    audit.record(db, action, actor=actor, target_type="api_key", target_id=key.id, ip=ip,
                 details=details or {"name": key.name, "kind": key.kind, "owner_id": key.user_id})


def _set_disabled(db: Session, actor: User, key_id: int, disabled: bool, ip: str | None) -> KeyRow:
    _require_admin(actor)
    key, owner = _find(db, key_id)
    if (key.disabled_at is not None) != disabled:
        key.disabled_at = utcnow() if disabled else None
        db.flush()
        _record(db, "api_key.disabled" if disabled else "api_key.enabled", actor, key, ip)
    return _row(key, owner)


def disable(db: Session, actor: User, key_id: int, *, ip: str | None = None) -> KeyRow:
    """The key stops working and stays in the lists (an admin; already disabled: nothing)."""
    return _set_disabled(db, actor, key_id, True, ip)


def enable(db: Session, actor: User, key_id: int, *, ip: str | None = None) -> KeyRow:
    """A disabled key works again (an admin; already enabled: nothing)."""
    return _set_disabled(db, actor, key_id, False, ip)


def revoke_own_keys(db: Session, user_id: int) -> int:
    """Delete every key of the account's own (audit of 5. 12., I1): its password was set anew by a link or by an
    admin, or it was signed out everywhere, so whoever held its session keeps no key made with it. How many."""
    found = list(db.scalars(select(ApiKey).where(ApiKey.kind == "personal", ApiKey.user_id == user_id)))
    for key in found:
        db.delete(key)
    db.flush()
    return len(found)


def revoke(db: Session, actor: User, key_id: int, *, own: bool = False, ip: str | None = None) -> None:
    """Delete the key; the log of its requests keeps its name. own=True: one of the actor's own keys
    (My account; any other is NotFound), else any key, for an admin."""
    if own:
        key = db.get(ApiKey, key_id) if known_id(key_id) else None
        if key is None or key.kind != "personal" or key.user_id != actor.id:
            raise NotFound()
    else:
        _require_admin(actor)
        key, _owner = _find(db, key_id)
    _record(db, "api_key.revoked", actor, key, ip)
    db.delete(key)
    db.flush()


def set_scopes(db: Session, actor: User, key_id: int, scopes: list[str], *, ip: str | None = None) -> KeyRow:
    """Choose what a service key reads (as create_service); a personal key has no scopes of its own.
    It holds from the next request."""
    _require_admin(actor)
    key, owner = _find(db, key_id)
    if key.kind != "service":
        raise Invalid([FieldProblem("scopes", PERSONAL_HAS_NO_SCOPES)])
    stored, problems = _scopes_problems(scopes)
    if problems:
        raise Invalid(problems)
    if key.scopes != stored:
        previous, key.scopes = key.scopes, stored
        db.flush()
        _record(db, "api_key.permissions_changed", actor, key, ip,
                {"name": key.name, "from": previous, "to": list(stored)})
    return _row(key, owner)


def limit_of(db: Session, key: ApiKey) -> KeyLimit | None:
    """What a request with the key reads within; None for a key not limited (key_selection)."""
    return key_selection.limit_of(db, key)


def selectable(db: Session, actor: User, kind: str) -> list[key_selection.SelectableProject]:
    """What a key of `kind` that `actor` makes or changes may be limited to (K4): a service key's
    choices are for the admins of the instance only."""
    if kind == "service":
        _require_admin(actor)
    return key_selection.selectable(db, actor, kind)


def set_rights(db: Session, actor: User, key_id: int, *, scopes: list[str] | None, project_ids: Iterable[object],
               workflow_ids: Iterable[object], ip: str | None = None) -> KeyRow:
    """Change what a key reads: a service key by an admin (as create_service), a personal
    key by its owner only (as create_personal: their own lists). Audit api_key.rights_changed when
    anything changed (K7). It holds from the next request."""
    key, owner = _find(db, key_id)
    if key.kind == "service":
        _require_admin(actor)
    elif key.user_id != actor.id:
        raise Forbidden(KEY_OF_ANOTHER)
    stored, (chosen_projects, chosen_workflows), problems = _rights(db, actor, key.kind, scopes, project_ids,
                                                                    workflow_ids)
    if problems:
        raise Invalid(problems)
    explicitly_everything = scopes in (None, [ALL_SCOPES]) and not chosen_projects and not chosen_workflows
    if key.limited and not explicitly_everything:
        # The choices the dialog cannot show stay: the key never opens up by a save (I1).
        kept_projects, kept_workflows = key_selection.kept(db, actor, key)
        chosen_projects += [project_id for project_id in kept_projects if project_id not in chosen_projects]
        chosen_workflows += [workflow_id for workflow_id in kept_workflows if workflow_id not in chosen_workflows]
    before = (list(key.scopes or []), *key_selection.chosen(db, key.id), key.limited)
    after = (stored, sorted(chosen_projects), sorted(chosen_workflows), bool(chosen_projects or chosen_workflows))
    if before != after:
        key.scopes = stored
        key_selection.store(db, key, chosen_projects, chosen_workflows)
        _record(db, "api_key.rights_changed", actor, key, ip,
                {"name": key.name, "from": {"scopes": before[0], "projects": before[1], "workflows": before[2]},
                 "to": {"scopes": after[0], "projects": after[1], "workflows": after[2]}})
    return _row(key, owner)


# --- the last use ------------------------------------------------------------------------------------

def needs_touch(key: ApiKey, now: datetime) -> bool:
    """Whether the key's last use is old enough (or missing) to be written again."""
    return key.last_used_at is None or now - key.last_used_at >= USE_INTERVAL


def touch(db: Session, key_id: int, now: datetime) -> None:
    """Record the key's last use. The condition repeats needs_touch in the database, so requests
    arriving together write it once and an older time never replaces a newer one."""
    db.execute(update(ApiKey).where(ApiKey.id == key_id, or_(ApiKey.last_used_at.is_(None),
                                                             ApiKey.last_used_at <= now - USE_INTERVAL))
               .values(last_used_at=now).execution_options(synchronize_session=False))
