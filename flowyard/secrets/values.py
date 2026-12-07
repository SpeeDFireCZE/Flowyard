# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential's values wherever they are kept (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24,
Task 3): in Flowyard (credentials/store.py) or in a connection to Infisical or Vault (its refs). A secret read
from a vault must carry the key of the credential's project or of the run's workflow - checked at every read,
so a key removed in the vault stops the runs. What a run reads is kept in memory for at most CACHE_SECONDS a
connection, environment and secret (many items do not ask the vault each time); never stored."""
from __future__ import annotations

import threading
import time
from typing import Any

from sqlalchemy.orm import Session

from ..credentials import store
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, Project, SecretStore, Workflow
from ..secret_box import SecretBox
from . import connections, keys
from .base import DID_NOT_ANSWER, REFUSED, REFUSED_SAYING, SAID, TOO_BIG, StoreFailed

NOT_ITS_SECRET = N_("The secret {secret} does not belong to this project or workflow.")
CACHE_SECONDS = 60
_CACHE: dict[tuple[int, str, str, str], tuple[str, frozenset[str], float]] = {}
_LOCK = threading.Lock()


def refs_of(credential: Credential, environment: str) -> dict[str, dict[str, Any]]:
    """field -> {"ref", "own"} of an environment of a credential kept in a vault."""
    return dict(((credential.refs or {}).get(environment)) or {})


def is_set(credential: Credential, environment: str) -> bool:
    if credential.store_id is None:
        return store.is_set(credential, environment)
    return bool(refs_of(credential, environment))


def names(box: SecretBox, credential: Credential, environment: str) -> list[str]:
    """Which values are set (their names, never the values)."""
    if credential.store_id is None:
        return store.names(box, credential, environment)
    return sorted(refs_of(credential, environment))


def allowed_keys(db: Session, credential: Credential, workflow_id: int | None) -> set[str]:
    """The keys a secret of this credential may carry: its project's, and its workflow's (one workflow's
    credential) or the run's workflow's."""
    found = {keys.existing(db, db.get(Project, credential.project_id))}
    workflow_of = credential.workflow_id or workflow_id
    workflow = db.get(Workflow, workflow_of) if workflow_of else None
    if workflow is not None:
        found.add(keys.existing(db, workflow))
    return {one for one in found if one}


def _outage(failed: StoreFailed) -> bool:
    """The store did not answer, refused Flowyard's own sign-in, or failed itself (5xx)."""
    if failed.message in (DID_NOT_ANSWER, REFUSED, REFUSED_SAYING, TOO_BIG):
        return True
    return failed.message == SAID and int(failed.values.get("status") or 0) >= 500


def _read(box: SecretBox, connection: SecretStore, environment: str, ref: str) -> tuple[str, frozenset[str]]:
    cache = (connection.id, connection.updated_at.isoformat() if connection.updated_at else "", environment, ref)
    with _LOCK:
        found = _CACHE.get(cache)
        if found and found[2] > time.monotonic():
            return found[0], found[1]
    from ..notifications import events  # plan 31: a store that fails, or answers again

    key = f"store:{connection.id}"
    try:
        value, carried = connections.client(box, connection).read(environment, ref)
    except StoreFailed as failed:
        if _outage(failed):  # a secret of its own that fails is no outage of the store (review I3)
            events.record_apart("store", key, True, {"store": connection.name,
                                                     "error": {"message": failed.message, "values": failed.values}})
        raise
    events.record_apart("store", key, False, {"store": connection.name})
    _remember(cache, value, carried)
    return value, carried


def _remember(cache: tuple[int, str, str, str], value: str, carried: frozenset[str]) -> None:
    """What a run read, kept CACHE_SECONDS; what expired goes at once (review of plan 24, minor 2)."""
    now = time.monotonic()
    with _LOCK:
        for old in [key for key, found in _CACHE.items() if found[2] <= now]:
            del _CACHE[old]
        if len(_CACHE) > 10_000:
            _CACHE.clear()
        _CACHE[cache] = (value, carried, now + CACHE_SECONDS)


def forget(connection_id: int | None = None) -> None:
    """The memory of what was read (all of it, or a connection's), e.g. after its credentials changed."""
    with _LOCK:
        for cache in [one for one in _CACHE if connection_id is None or one[0] == connection_id]:
            del _CACHE[cache]


def values(db: Session, box: SecretBox, credential: Credential, environment: str, workflow_id: int | None) -> dict[str, str]:
    """The values of an environment of a credential for a run of `workflow_id`; StepFailed in words when a vault
    fails or a secret no longer belongs here."""
    if credential.store_id is None:
        return store.get(box, credential, environment) or {}
    connection = db.get(SecretStore, credential.store_id)
    allowed = allowed_keys(db, credential, workflow_id)
    found = {}
    for field, ref in refs_of(credential, environment).items():
        try:
            value, carried = _read(box, connection, environment, str(ref.get("ref") or ""))
        except StoreFailed as failed:
            raise StepFailed(failed.message, **failed.values) from None
        if not carried & allowed:
            raise StepFailed(NOT_ITS_SECRET, secret=str(ref.get("ref") or "")[:200])
        found[field] = value
    return found
