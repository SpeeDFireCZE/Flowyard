# SPDX-License-Identifier: AGPL-3.0-or-later
"""A credential's own secrets on their way into a vault, out of it, and from one to another (audit of 24. 12. 2026).

A vault takes its time and may fail at any moment, so nothing of the database is held while it is asked, and nothing is
lost on the way: what is new is written first (write), then the database takes it, and only then what is not wanted any
more is deleted (clean). When the vault or the database fails before that, what was written is taken back (undoing). One
change of a credential at a time (alone): each reads what is there and writes it whole."""
from __future__ import annotations

import dataclasses
import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit
from ..i18n_keys import N_
from ..models import CREDENTIAL_ENVIRONMENTS, Credential, SecretStore
from ..projects import FieldProblem, Invalid
from ..secret_box import SecretBox
from ..secrets import connections, placing
from ..secrets.base import GONE, Client, StoreFailed, words
from .kinds import KEPT, REFERENCED, REQUIRED

log = logging.getLogger("flowyard.credentials")

BUSY = N_("Somebody is changing this credential just now. Try again in a moment.")
HALF_WRITTEN = N_("The vault {name} failed half-way and did not take the former values back: write them again.")
WAIT = 45  # seconds a change waits for the one before it
_changing: dict[int, threading.Lock] = {}
_guard = threading.Lock()


def refused(failed: StoreFailed) -> Invalid:
    return Invalid([FieldProblem("store", failed.message, failed.values)])


@contextmanager
def alone(db: Session, credential_id: int) -> Iterator[None]:
    """One change of the credential at a time; the session, let go while it waits, knows nothing of before."""
    db.commit()
    with _guard:
        lock = _changing.setdefault(credential_id, threading.Lock())
    if not lock.acquire(timeout=WAIT):
        raise Invalid([FieldProblem("store", BUSY)])
    try:
        db.expire_all()
        yield
    finally:
        lock.release()


# what takes back each write into a vault, and the mark of the place it made there (None: it was there before)
Back = list[tuple[str | None, Callable[[], None]]]


def _taken(db: Session, made: set[str]) -> bool:
    """Whether a credential of the database has one of the places just made: the connection may go between a commit and its
    answer, and the only values there were went from the vault. True too when nobody can say: one too many does no harm."""
    try:
        return any(placing.mark_of(refs, environment) in made for environment in CREDENTIAL_ENVIRONMENTS for refs in db.scalars(
            select(Credential.refs).where(Credential.store_id.is_not(None))))
    except Exception:  # noqa: BLE001 - the database is away
        return True
    finally:
        db.rollback()


@contextmanager
def undoing(db: Session) -> Iterator[Back]:
    """What the block writes into a vault it can take back: whatever fails after it, the commit too, takes it back, the
    last first. A vault that fails is Invalid."""
    back: Back = []
    try:
        yield back
    except BaseException as error:
        db.rollback()  # nothing of it is held while the vault is asked again
        made = {mark for mark, _undo in back if mark}
        if made and _taken(db, made):
            raise
        for _mark, undo in reversed(back):
            try:
                undo()
            except StoreFailed as failed:
                log.warning("what was written into the vault %s could not be taken back: %s", failed.values.get("name"),
                            words(failed, "en"))
                raise Invalid([FieldProblem("store", HALF_WRITTEN, {"name": failed.values.get("name")})]) from error
        if isinstance(error, StoreFailed):
            raise refused(error) from None
        raise


def _read(client: Client, environment: str, named: dict[str, str]) -> dict[str, str]:
    """The values of own secrets (field -> ref); one no longer there is left out."""
    found = {}
    for field, ref in named.items():
        try:
            found[field] = client.read(environment, ref).value
        except StoreFailed as failed:
            if failed.message != GONE:
                raise
    return found


def read_kept(client: Client | None, refs: placing.Refs | None, values: dict[str, dict[str, str]],
              moving: bool) -> dict[str, dict[str, str]]:
    """`values` of each environment with the ones that stay as they are (KEPT) read from where they are now. Out of a
    vault that does not give them, each is asked for (Invalid): none is dropped without a word."""
    wanted = {environment: [field for field, value in given.items() if value is KEPT] for environment, given in values.items()}
    found: dict[str, dict[str, str]] = {environment: {} for environment in values}
    problems: list[FieldProblem] = []
    try:
        for environment, fields in wanted.items():
            named = placing.own(refs, environment)
            found[environment] = _read(client, environment, {field: named[field] for field in fields}) if fields else {}
    except StoreFailed as failed:
        problems = refused(failed).problems
        if not moving:
            raise Invalid(problems) from None
    problems += [FieldProblem(f"{environment}.{field}", REQUIRED) for environment, fields in wanted.items()
                 for field in fields if field not in found[environment]]
    if problems:
        raise Invalid(problems)
    return {environment: {**given, **found[environment]} for environment, given in values.items()}


def write(client: Client, name: str, carried: set[str], environment: str, values: dict[str, str],
          references: dict[str, str], refs: placing.Refs | None, back: Back) -> tuple[str | None, dict]:
    """The environment's secrets made `values` in the credential's place `refs` (None: a new one): (the mark of its own
    secrets there, what it names). What was there before is put back when `back` is called."""
    before, mark = placing.own(refs, environment), placing.mark_of(refs, environment)
    own = {field: value for field, value in values.items() if value is not REFERENCED}
    foreign = {**placing.foreign(refs, environment), **references}
    found = {field: {"ref": foreign[field], "own": False} for field, value in values.items() if value is REFERENCED}
    if not own:
        return None, found
    if before and mark:
        there = _read(client, environment, before)
        back.append((None, lambda: client.anew().put_own(environment, mark, name, there, carried, existing=before) if there
                     else client.anew().delete_own(environment, mark)))
    else:  # a name of its own: Azure gives that of a deleted secret to nobody for ninety days
        mark = placing.new_mark()
        back.append((mark, lambda: client.anew().delete_own(environment, mark)))
    written = client.put_own(environment, mark, name, own, carried, existing=before)
    return mark, {**found, **{field: {"ref": ref, "own": True} for field, ref in written.items()}}


@dataclasses.dataclass(frozen=True)
class Left:
    """Secrets of a credential's own that nobody needs once the database has let them go."""

    credential_id: int
    client: Client
    refs: placing.Refs
    environments: tuple[str, ...] = CREDENTIAL_ENVIRONMENTS

    def names(self) -> list[str]:
        return placing.names(self.refs, self.environments)


def left(db: Session, box: SecretBox, credential: Credential) -> Left | None:
    """Those of a credential that goes, or moves elsewhere; None when it keeps its values in Flowyard."""
    connection = db.get(SecretStore, credential.store_id) if credential.store_id is not None else None
    return Left(credential.id, connections.client(box, connection), credential.refs or {}) if connection else None


def reachable(gone: Left) -> None:
    """Invalid when the vault does not say whether the credential's own secrets are there: asked before anything is
    deleted, since a deletion refused half-way had already taken the production one."""
    try:
        for environment in CREDENTIAL_ENVIRONMENTS:
            mark = placing.mark_of(gone.refs, environment)
            if mark:
                gone.client.holds(environment, mark)
    except StoreFailed as failed:
        raise refused(failed) from None


def clean(db: Session, actor: Any, gone: Iterable[Left | None], ip: str | None) -> list[str]:
    """The secrets deleted from their vaults, after the commit that let them go, and the audit of it (the caller commits);
    the names of the vaults that keep some, having failed."""
    said, keep = [], []
    for one in gone:
        if one is None:
            continue
        try:
            for environment in one.environments:
                mark = placing.mark_of(one.refs, environment)
                if mark:  # though it names nothing there: 1.2.2 made an empty one beside a referenced secret
                    one.client.anew().delete_own(environment, mark)
            if one.names():
                said.append((one.credential_id, "credential.vault_secrets_deleted",
                             {"store": one.client.name, "names": one.names()}))
        except StoreFailed as failed:
            keep.append(one.client.name)
            said.append((one.credential_id, "credential.left_in_vault", {"store": one.client.name, "why": failed.message}))
    for credential_id, action, details in said:
        audit.record(db, action, actor=actor, actor_email=None if actor else "trash", target_type="credential",
                     target_id=credential_id, details=details, ip=ip)
    return list(dict.fromkeys(keep))
