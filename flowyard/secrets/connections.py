# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connections to the vaults: Infisical, HashiCorp Vault, AWS Secrets Manager and Azure Key Vault (spec
2026-11-29-flowyard-secret-stores-design.md; plans 24 and 46): only an admin of the instance makes, changes, tests and
deletes them; how Flowyard signs in there (a client secret, token, secret ID or access key) is kept encrypted with the
instance's key and never shown again (left empty on Edit, kept); every change and test audited."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, instance_settings, projects, roles
from ..db import added, begin_writing
from ..i18n_keys import N_
from ..models import Credential, SecretStore, User, utcnow
from ..net.hosts import is_web_address
from ..projects import FieldProblem, Invalid, NotFound
from ..secret_box import SecretBox
from ..text_keys import by_name, fold
from .base import StoreFailed, ask_again
from .aws import Aws
from .azure import Azure
from .infisical import Infisical
from .vault import Vault

FIELDS = {"infisical": ("site", "project_id", "production_environment", "uat_environment", "folder", "client_id",
                        "client_secret"),
          "vault": ("address", "namespace", "mount", "production_path", "uat_path", "auth", "token", "role_id",
                    "secret_id"),
          # plan 46: AWS Secrets Manager (an IAM access key) and Azure Key Vault (a service principal)
          "aws": ("aws_region", "aws_production_prefix", "aws_uat_prefix", "aws_access_key_id", "aws_secret_access_key"),
          "azure": ("azure_vault_url", "azure_tenant_id", "azure_client_id", "azure_production_prefix",
                    "azure_uat_prefix", "azure_client_secret")}
SECRET_FIELDS = frozenset({"client_secret", "token", "secret_id", "aws_secret_access_key", "azure_client_secret"})
DEFAULTS = {"production_environment": "prod", "uat_environment": "staging", "folder": "/flowyard", "mount": "secret",
            "production_path": "flowyard/production", "uat_path": "flowyard/uat", "auth": "token",
            "aws_production_prefix": "flowyard/production/", "aws_uat_prefix": "flowyard/uat/",
            "azure_production_prefix": "flowyard-production-", "azure_uat_prefix": "flowyard-uat-"}
OPTIONAL = {"infisical": frozenset({"folder"}), "vault": frozenset({"namespace"}), "aws": frozenset(),
            "azure": frozenset()}
ADDRESSES = frozenset({"site", "address", "azure_vault_url"})
PREFIXES = {"aws": ("aws_production_prefix", "aws_uat_prefix"), "azure": ("azure_production_prefix", "azure_uat_prefix")}
PREFIX_SIGNS = {"aws": re.compile(r"[A-Za-z0-9/_+=.@-]{1,100}"), "azure": re.compile(r"[A-Za-z0-9-]{1,60}")}
REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d{1,2}")
BAD_PREFIX = N_("Letters, digits and the signs a name of this vault may have.")
BAD_REGION = N_("A region such as eu-central-1.")
PATHS = frozenset({"folder", "mount", "production_path", "uat_path"})
MAX_NAME, MAX_VALUE = 100, 2000

MAY_NOT = N_("Only an admin of the instance connects vaults.")
NAME_MISSING = N_("A name has 1 to 100 characters.")
NAME_TAKEN = N_("Another connection has this name.")
UNKNOWN_KIND = N_("Choose Infisical, Vault, AWS Secrets Manager or Azure Key Vault.")
REQUIRED = N_("Fill this in.")
BAD_ADDRESS = N_("An address starts with http:// or https:// and names a server, such as https://vault.example.com:8200.")
BAD_PATH = N_("A path of letters, digits, -, _, . and /.")
BAD_AUTH = N_("Choose a token or AppRole.")
TOO_LONG = N_("A value has at most 2000 characters.")
IN_USE = N_("Credentials keep their values here: {names}.")
AGAIN = instance_settings.SECRET_AGAIN  # one sentence for every kept secret
SAME_PLACE = N_("Production and UAT need places of their own.")
PLACE_IN_USE = N_("Credentials keep their values here: move them first.")
# What says where Flowyard signs in: changed, its secret is typed again (review of plan 24, I1: a kept token went
# to a new host); what says where the values are: not changed while credentials keep theirs there (minor 12).
WHERE = frozenset({"site", "address", "namespace", "aws_region", "aws_access_key_id", "azure_vault_url",
                   "azure_tenant_id", "azure_client_id"})
PLACES = frozenset({"project_id", "production_environment", "uat_environment", "folder", "mount", "production_path",
                    "uat_path", "aws_production_prefix", "aws_uat_prefix", "azure_production_prefix",
                    "azure_uat_prefix"})


def _secret(box: SecretBox, store: SecretStore) -> dict[str, str]:
    return json.loads(box.decrypt(store.secret)) if store.secret else {}


def _checked(db: Session, kind: str, name: str, values: dict[str, Any], before: SecretStore | None,
             box: SecretBox) -> tuple[str, dict[str, str], dict[str, str]]:
    """(name, settings, secret) of a form, or Invalid with what is wrong at its fields."""
    problems: list[FieldProblem] = []
    name = (name or "").strip()
    if not 1 <= len(name) <= MAX_NAME:
        problems.append(FieldProblem("name", NAME_MISSING))
    elif any(fold(store.name) == fold(name) and store is not before for store in list_stores(db)):
        problems.append(FieldProblem("name", NAME_TAKEN))  # in Python: SQLite's lower() knows only ASCII
    if kind not in FIELDS:
        raise Invalid([*problems, FieldProblem("kind", UNKNOWN_KIND)])
    old_settings = dict(before.settings) if before else {}
    old_secret = _secret(box, before) if before else {}
    settings: dict[str, str] = {}
    secret: dict[str, str] = {}
    auth = str(values.get("auth") or old_settings.get("auth") or DEFAULTS["auth"]) if kind == "vault" else ""
    for field in FIELDS[kind]:
        given = str(values.get(field) or "").strip()
        if len(given) > MAX_VALUE:
            problems.append(FieldProblem(field, TOO_LONG))
        if field in SECRET_FIELDS:
            kept = given or old_secret.get(field, "")
            wanted = kind != "vault" or (field == "token") == (auth == "token")
            if wanted and not kept:
                problems.append(FieldProblem(field, REQUIRED))
            if wanted and kept:
                secret[field] = kept
            continue
        # an optional one emptied on Edit goes; the others, shown filled in, stay (a client may leave them out)
        kept = given or (old_settings.get(field) if before and (field not in OPTIONAL[kind] or field not in values)
                         else "") or DEFAULTS.get(field, "")
        if field == "role_id" and auth != "approle":
            kept = ""
        elif not kept and field not in OPTIONAL[kind]:
            problems.append(FieldProblem(field, REQUIRED))
        if kept and field in ADDRESSES and not is_web_address(kept):
            problems.append(FieldProblem(field, BAD_ADDRESS))
        if kept and field in PATHS and not all(part and all(sign.isalnum() or sign in "-_." for sign in part)
                                                 for part in kept.strip("/").split("/") if kept.strip("/")):
            problems.append(FieldProblem(field, BAD_PATH))
        if field == "auth" and kept not in ("token", "approle"):
            problems.append(FieldProblem(field, BAD_AUTH))
        if kept and field in PREFIXES.get(kind, ()) and not PREFIX_SIGNS[kind].fullmatch(kept):
            problems.append(FieldProblem(field, BAD_PREFIX))
        if kept and field == "aws_region" and not REGION.fullmatch(kept):
            problems.append(FieldProblem(field, BAD_REGION))
        settings[field] = kept
    _places_apart(kind, settings, problems)
    if before is not None:
        _unchanged_where_needed(db, kind, values, before, old_settings, settings, problems)
    if problems:
        raise Invalid(problems)
    return name, settings, secret


def _places_apart(kind: str, settings: dict[str, str], problems: list[FieldProblem]) -> None:
    """Production and UAT in places of their own (review of plan 24, I3: writing one deleted the other's)."""
    if kind == "infisical":
        if settings.get("production_environment") == settings.get("uat_environment"):
            problems.append(FieldProblem("uat_environment", SAME_PLACE))
        return
    if kind in PREFIXES:  # a prefix never begins the other (plan 46)
        first, second = (settings.get(field, "") for field in PREFIXES[kind])
        if first.startswith(second) or second.startswith(first):
            problems.append(FieldProblem(PREFIXES[kind][1], SAME_PLACE))
        return
    first, second = settings.get("production_path", "").strip("/"), settings.get("uat_path", "").strip("/")
    if first == second or first.startswith(second + "/") or second.startswith(first + "/"):
        problems.append(FieldProblem("uat_path", SAME_PLACE))


def _unchanged_where_needed(db: Session, kind: str, values: dict[str, Any], before: SecretStore,
                            old_settings: dict[str, Any], settings: dict[str, str], problems: list[FieldProblem]) -> None:
    if any(settings.get(field, "") != (old_settings.get(field) or "") for field in WHERE & set(FIELDS[kind])):
        for field in sorted(SECRET_FIELDS & set(FIELDS[kind])):
            wanted = kind != "vault" or (field == "token") == (settings.get("auth") == "token")
            if wanted and not str(values.get(field) or "").strip():
                problems.append(FieldProblem(field, AGAIN))
    if db.scalar(select(Credential.id).where(Credential.store_id == before.id).limit(1)):
        for field in sorted(PLACES & set(FIELDS[kind])):
            if settings.get(field, "") != (old_settings.get(field) or ""):
                problems.append(FieldProblem(field, PLACE_IN_USE))


def view(store: SecretStore) -> dict[str, Any]:
    """What a page shows of a connection: its settings and which of its secrets are set, by name only."""
    settings = dict(store.settings or {})
    return {"id": store.id, "name": store.name, "kind": store.kind,
            "settings": {key: value for key, value in settings.items() if not key.startswith("_")},
            "secrets_set": sorted(settings.get("_secrets_set") or [])}


def list_stores(db: Session) -> list[SecretStore]:
    return by_name(db.scalars(select(SecretStore)))


def get(db: Session, store_id: Any) -> SecretStore:
    store = projects.by_id(db, SecretStore, store_id)
    if store is None:
        raise NotFound()
    return store


def create(db: Session, actor: User, box: SecretBox, *, name: str, kind: str, values: dict[str, Any],
           ip: str | None = None) -> SecretStore:
    roles.require_admin(actor, MAY_NOT)
    name, settings, secret = _checked(db, kind, name, values, None, box)
    now = utcnow()
    store = SecretStore(name=name, kind=kind, settings={**settings, "_secrets_set": sorted(secret)},
                        secret=box.encrypt(json.dumps(secret)) if secret else None, created_by=actor.id,
                        created_at=now, updated_at=now)
    if not added(db, store):  # another admin took the name meanwhile
        raise Invalid([FieldProblem("name", NAME_TAKEN)])
    audit.record(db, "secret_store.created", actor=actor, target_type="secret_store", target_id=store.id,
                 details={"name": name, "kind": kind}, ip=ip)
    return store


def update(db: Session, actor: User, box: SecretBox, store_id: Any, *, name: str, values: dict[str, Any],
           ip: str | None = None) -> SecretStore:
    roles.require_admin(actor, MAY_NOT)
    store = get(db, store_id)
    name, settings, secret = _checked(db, store.kind, name, values, store, box)
    try:
        with projects.not_found_if_gone(db, (SecretStore, store.id)):
            store.name, store.settings = name, {**settings, "_secrets_set": sorted(secret)}
            store.secret = box.encrypt(json.dumps(secret)) if secret else None
            store.updated_at = utcnow()
            db.flush()
    except IntegrityError:  # another admin took the name meanwhile
        raise Invalid([FieldProblem("name", NAME_TAKEN)]) from None
    audit.record(db, "secret_store.updated", actor=actor, target_type="secret_store", target_id=store.id,
                 details={"name": name}, ip=ip)
    return store


def delete(db: Session, actor: User, store_id: Any, *, ip: str | None = None) -> None:
    roles.require_admin(actor, MAY_NOT)
    store = get(db, store_id)
    begin_writing(db)
    if db.scalar(select(SecretStore.id).where(SecretStore.id == store.id).with_for_update()) is None:
        raise NotFound()  # another admin deleted it meanwhile
    using = list(db.scalars(select(Credential.name).where(Credential.store_id == store.id).order_by(Credential.name)))
    if using:  # their values are there: it stays (the foreign key says so too, and one being kept there now waits)
        raise Invalid([FieldProblem(None, IN_USE, {"names": ", ".join(using[:10]) + (" …" if len(using) > 10 else "")})])
    audit.record(db, "secret_store.deleted", actor=actor, target_type="secret_store", target_id=store.id,
                 details={"name": store.name}, ip=ip)
    from ..notifications import events

    events.forget(db, f"store:{store.id}")  # a new store with this id starts from nothing (review of plan 31, I6)
    if instance_settings.credential_store_default(db) == store.id:  # nor is it where new credentials go
        instance_settings.set_credential_store_policy(db, None, locked=instance_settings.credential_store_locked(db),
                                                      actor=actor, ip=ip)
    db.delete(store)
    db.flush()


def client(box: SecretBox, store: SecretStore) -> Infisical | Vault | Aws | Azure:
    settings = {key: value for key, value in (store.settings or {}).items() if not key.startswith("_")}
    kind = {"infisical": Infisical, "aws": Aws, "azure": Azure}.get(store.kind, Vault)
    return kind(store.name, settings, _secret(box, store))


def test(db: Session, actor: User, box: SecretBox, store_id: Any, *, ip: str | None = None) -> float | None:
    """Sign in and list both environments; StoreFailed in words when it fails (audited either way). The seconds a token
    of one's own has left, renewed if it may; None when nothing ends."""
    roles.require_admin(actor, MAY_NOT)
    store = get(db, store_id)
    asked, failed, left = client(box, store), None, None
    db.commit()  # nothing of the database is held while the vault answers
    ask_again()
    try:
        asked.test()
        left = asked.keep_alive()
    except StoreFailed as error:
        failed = error
    audit.record(db, "secret_store.tested", actor=actor, target_type="secret_store", target_id=store.id,
                 details={"name": store.name, "works": failed is None}, ip=ip)
    if failed is not None:
        raise failed
    return left
