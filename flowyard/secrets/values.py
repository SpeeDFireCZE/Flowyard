# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential's values wherever they are kept (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24,
Task 3): in Flowyard (credentials/store.py) or in a connection to a vault (its refs). A secret read from a vault must
carry the key of the credential's project or of the run's workflow - checked at every read, so a key removed in the
vault stops the runs - and, when it is only referenced, be nobody's own.

reader() says everything the database knows and gives what asks the vault: nothing of the database is held while it
answers. What a run reads is kept in memory for at most CACHE_SECONDS (many items do not ask the vault each time), under
the last change of the credential, so what was just saved is read; never stored. Who reads the same meanwhile waits for
that answer, but for no longer than `patience`: a stranger's call to a webhook must not hold a thread of the server for
as long as a vault is silent."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from ..credentials import store
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, Project, SecretStore, Workflow
from ..secret_box import SecretBox
from . import connections, keys, placing
from .base import DID_NOT_ANSWER, SILENT, SILENT_FOR, TIMEOUT, Client, Secret, StoreFailed

NOT_ITS_SECRET = N_("The secret {secret} does not belong to this project or workflow.")
ANOTHERS = N_("The secret {secret} is the own one of another credential: choose another in its place.")
CACHE_SECONDS = 60
MOST = 10_000  # secrets kept in memory
_CACHE: dict[tuple[Any, ...], tuple[Secret, float]] = {}
_asked: dict[tuple[Any, ...], tuple[threading.Event, float]] = {}  # what is asked just now, and since when
_LOCK = threading.Lock()


def is_set(credential: Credential, environment: str) -> bool:
    if credential.store_id is None:
        return store.is_set(credential, environment)
    return bool((credential.refs or {}).get(environment))


def names(box: SecretBox, credential: Credential, environment: str) -> list[str]:
    """Which values are set (their names, never the values)."""
    if credential.store_id is None:
        return store.names(box, credential, environment)
    return sorted((credential.refs or {}).get(environment) or {})


def allowed_keys(db: Session, credential: Credential, workflow_id: int | None) -> set[str]:
    """The keys a secret of this credential may carry: its project's, and its workflow's (one workflow's
    credential) or the run's workflow's."""
    found = {keys.existing(db, db.get(Project, credential.project_id))}
    workflow_of = credential.workflow_id or workflow_id
    workflow = db.get(Workflow, workflow_of) if workflow_of else None
    if workflow is not None:
        found.add(keys.existing(db, workflow))
    return {one for one in found if one}


def _ask(store_id: int, client: Client, environment: str, ref: str) -> Secret:
    from ..notifications import events  # plan 31: a store that fails, or answers again

    try:
        found = client.read(environment, ref)
    except StoreFailed as failed:
        if failed.outage:  # a secret of its own that fails is no outage of the store (review I3)
            events.store_said(store_id, client.name, failed)
        raise
    events.store_said(store_id, client.name, None)
    return found


def _kept(key: tuple[Any, ...]) -> Secret | None:
    found = _CACHE.get(key)
    return found[0] if found and found[1] > time.monotonic() else None


def _remember(key: tuple[Any, ...], found: Secret) -> None:
    """What a run read, kept CACHE_SECONDS; what expired goes at once (review of plan 24, minor 2)."""
    now = time.monotonic()
    for old in [one for one, (_found, until) in _CACHE.items() if until <= now]:
        del _CACHE[old]
    if len(_CACHE) > MOST:
        _CACHE.clear()
    _CACHE[key] = (found, now + CACHE_SECONDS)


def _read(key: tuple[Any, ...], store_id: int, client: Client, environment: str, ref: str, patience: float) -> Secret:
    while True:
        with _LOCK:
            found = _kept(key)
            if found is not None:
                return found
            if key not in _asked:
                _asked[key] = threading.Event(), time.monotonic()
                break
            answered, since = _asked[key]
        if not answered.wait(max(0.0, since + patience - time.monotonic())):
            raise StoreFailed(DID_NOT_ANSWER, name=client.name, why_said=SILENT, seconds=SILENT_FOR)
    try:
        found = _ask(store_id, client, environment, ref)
        with _LOCK:
            _remember(key, found)
        return found
    finally:
        with _LOCK:
            _asked.pop(key)[0].set()


def reader(db: Session, box: SecretBox, credential: Credential, environment: str, workflow_id: int | None,
           patience: float = TIMEOUT) -> Callable[[], dict[str, str]]:
    """What reads the values of an environment of a credential for a run of `workflow_id`; StepFailed in words when a
    vault fails or a secret no longer belongs here."""
    if credential.store_id is None:
        kept = store.get(box, credential, environment) or {}
        return lambda: kept
    connection = db.get(SecretStore, credential.store_id)
    client, allowed = connections.client(box, connection), allowed_keys(db, credential, workflow_id)
    refs = {field: (ref, own) for own, named in ((True, placing.own), (False, placing.foreign))
            for field, ref in named(credential.refs, environment).items()}
    about = (connection.id, connection.updated_at, credential.id, credential.updated_at, environment)

    def read() -> dict[str, str]:
        found, asking = {}, client.anew()
        for field, (ref, own) in refs.items():
            try:
                secret = _read((*about, ref), about[0], asking, environment, ref, patience)
            except StoreFailed as failed:
                raise StepFailed(failed.message, **failed.values) from None
            if secret.own and not own:
                raise StepFailed(ANOTHERS, secret=ref[:200])
            if not secret.keys & allowed:
                raise StepFailed(NOT_ITS_SECRET, secret=ref[:200])
            found[field] = secret.value
        return found

    return read
