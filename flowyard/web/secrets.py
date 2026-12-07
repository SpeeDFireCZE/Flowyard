# SPDX-License-Identifier: AGPL-3.0-or-later
"""Values shown once that must not travel in an address or be stored: a freshly made API key.

The database keeps only a key's SHA-256, so the page that answers its form is the only place the
whole key is ever seen (R7). The form redirects with a random handle in the address (?key=<handle>)
instead of the key; the key waits here, in the memory of Flowyard's one process, for LIFETIME
seconds, and the page after the redirect takes it once (take_secret): a reload, the way back or a
second tab finds nothing. A value is bound to the account that made it and to the page it belongs
to (`place`: "account" or "settings"), so a handle that leaked through a log of addresses shows
nobody else anything. Nothing of it reaches the database, a file or a log, and a restart forgets it
all: a key made just before is not shown, and its row says so (make a new one).

The memory has a ceiling: past HELD_MAX values the oldest go first. A key needs a signed-in account
with the right to make one, so a thousand is far more than people ever have waiting."""
# Adapted from Jellyscope (jellyscope/web/base.py hold_secret and take_secret, same author): there the
# handle goes into the session cookie; here it goes into the address, so the value is bound to its
# account and page, and the lifetime is fixed at ten minutes.
from __future__ import annotations

import dataclasses
import secrets
import threading
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from .. import api_keys
from ..models import ApiKey, User

LIFETIME = 600.0  # seconds a value waits to be shown
HELD_MAX = 1000
now = time.monotonic  # the clock (tests move it)


@dataclasses.dataclass(frozen=True)
class _Held:
    value: str
    owner_id: int
    place: str
    until: float


# handle -> what waits under it; the oldest first (the order of insertion).
_held: dict[str, _Held] = {}
# The routes run in the thread pool, several at once.
_lock = threading.Lock()


def hold_secret(value: str, *, owner_id: int, place: str) -> str:
    """Keep `value` for LIFETIME seconds for the account `owner_id` on the page `place`; returns the
    handle that goes into the address in its place."""
    handle = secrets.token_urlsafe(32)
    moment = now()
    with _lock:
        for expired in [key for key, held in _held.items() if held.until <= moment]:
            del _held[expired]
        while len(_held) >= HELD_MAX:
            del _held[next(iter(_held))]
        _held[handle] = _Held(value, owner_id, place, moment + LIFETIME)
    return handle


def take_secret(handle: Any, *, owner_id: int, place: str) -> str | None:
    """The value under `handle`, once: it is forgotten as it is read. None for an unknown, expired or
    forgotten handle, and for another account or page (whose look does not use it up)."""
    if not isinstance(handle, str) or not handle:
        return None
    with _lock:
        held = _held.get(handle)
        if held is None or held.owner_id != owner_id or held.place != place:
            return None
        del _held[handle]
    return held.value if held.until > now() else None


@dataclasses.dataclass(frozen=True)
class NewKey:
    """A key made just before, for the card that shows it once. `token` None: the address named one,
    but it is gone (shown already, expired, a restart, or revoked meanwhile)."""

    name: str | None
    token: str | None


def take_new_key(request: Request, db: Session, user: User, place: str) -> NewKey | None:
    """The key the address names (?key=<handle>) for this account and page, taken from the memory
    once; None when the address names none."""
    handle = request.query_params.get("key")
    if not handle:
        return None
    token = take_secret(handle, owner_id=user.id, place=place)
    key = db.scalar(select(ApiKey).where(ApiKey.token_hash == api_keys.fingerprint(token))) if token else None
    return NewKey(key.name, token) if key is not None else NewKey(None, None)
