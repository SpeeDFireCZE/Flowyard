# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log of API requests (design of users and API keys, R9): one row in api_requests for every
request made with a key that exists, also a refused one, written after the answer has gone out
(web.api_log_middleware).

A row keeps the key as it was (its id and its name at the time; revoking the key leaves the name),
its owner, the method, the path without the query string, the status, the client's address and how
long the answer took. The path never keeps a key: one put there by mistake is hidden, and the query
string, where a client may have put one, is left out altogether. Characters that are not printable
become "?" (PostgreSQL refuses a NUL in text, and the row would be lost).

The log is put aside into a file at its size or after its days (log_rotation.py). The admins of the
instance read it a page at a time (page())."""
# Adapted from Jellyscope (jellyscope/api.py: record_use, and jellyscope/applog.py: write_api and
# read_api; same author): refused requests are written too, and a path is cut to a fixed length.
from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from . import api_keys
from .i18n_keys import N_
from .models import MAX_API_PATH, ApiKey, ApiRequest, User
from .projects import known_id
from .roles import require_admin

PAGE_SIZE = 25
MAX_METHOD = 10
MAX_CLIENT_IP = 64
# What a key in a path is replaced with. A key is the prefix and 43 characters; from 16 on, a
# value after the prefix is taken for one (or for the start of one).
HIDDEN_KEY = "[hidden key]"
_KEY_LIKE = re.compile(re.escape(api_keys.PREFIX) + r"[A-Za-z0-9_-]{16,}")
# The part of a key after its prefix, when it is long enough not to hide ordinary text by chance.
_MIN_SECRET = 16

LOG_FORBIDDEN = N_("Only the admins of the instance see how the API is used.")


@dataclasses.dataclass(frozen=True)
class RequestRow:
    """One request of the log. `key_id` is None once the key was revoked (`key_name` stays);
    the owner is None for a service key and once the owner was deleted."""

    id: int
    at: datetime
    key_id: int | None
    key_name: str
    owner_id: int | None
    owner_name: str | None
    method: str
    path: str
    status: int
    client_ip: str | None
    duration_ms: int


@dataclasses.dataclass(frozen=True)
class Page:
    """One page of a log (audit_log's too). `page` is the page shown: one past the end shows the last."""

    items: list[Any]  # RequestRow; audit_log.Event of the audit
    total: int
    page: int
    pages: int


def shown_page(total: int, page: int) -> tuple[int, int]:
    """(the page shown when `page` is asked for, how many there are) of a log with `total` entries."""
    pages = max(1, math.ceil(total / PAGE_SIZE))
    return min(max(page, 1), pages), pages


def clean_path(path: str, token: str | None = None) -> str:
    """The path as the log keeps it: the request's own key `token` (also its part after the prefix)
    and anything that looks like a key hidden, characters that are not printable as "?", at most
    MAX_API_PATH characters."""
    if token:
        for value in (token, token.removeprefix(api_keys.PREFIX)):
            if len(value) >= _MIN_SECRET:
                path = path.replace(value, HIDDEN_KEY)
    path = _KEY_LIKE.sub(HIDDEN_KEY, path)
    return "".join(char if char.isprintable() else "?" for char in path)[:MAX_API_PATH]


def record(db: Session, key: ApiKey, *, at: datetime, method: str, path: str, status: int,
           client_ip: str | None, duration_ms: int, token: str | None = None, key_gone: bool = False) -> None:
    """Add the row of one request made with `key`, as the request found it (`token`: the key as the request
    sent it, hidden if the path holds it). `key_gone`: the key went before the write (its foreign key failed), so
    the row is written as a revoke leaves the older ones: without the key, with its name, and with
    its owner while the owner's account is there."""
    owner_id = key.user_id
    if key_gone and owner_id is not None:
        owner_id = db.scalar(select(User.id).where(User.id == owner_id))
    db.add(ApiRequest(at=at, key_id=None if key_gone else key.id, key_name=key.name, owner_id=owner_id,
                      method=method[:MAX_METHOD], path=clean_path(path, token), status=status,
                      client_ip=client_ip[:MAX_CLIENT_IP] if client_ip else None, duration_ms=max(0, duration_ms)))


# The log as text: its download, and the files the rotation makes of it (log_rotation.py)
COLUMNS = ("time (UTC)", "status", "method", "path", "key", "owner", "client", "duration ms", "key id", "owner id", "number")


def line_of(item: RequestRow) -> tuple[str, ...]:
    return (f"{item.at:%Y-%m-%d %H:%M:%S}", str(item.status), item.method, item.path,
            item.key_name + ("" if item.key_id is not None else " (revoked)"), item.owner_name or "", item.client_ip or "",
            str(item.duration_ms), str(item.key_id or ""), str(item.owner_id or ""), str(item.id))


SERVICE_KEYS = "service"  # the user filter for the requests of service keys (no owner)


def _conditions(key_id: int | None, owner: int | str | None, ip_prefix: str | None) -> list[Any]:
    """The filters of the log: one key, one owner (or SERVICE_KEYS: the keys without one), and
    addresses that start with `ip_prefix`. An id that cannot exist matches nothing."""
    conditions: list[Any] = []
    if key_id is not None:
        conditions.append(ApiRequest.key_id == key_id if known_id(key_id) else false())
    if owner == SERVICE_KEYS:
        conditions.append(ApiRequest.owner_id.is_(None))
    elif owner is not None:
        conditions.append(ApiRequest.owner_id == owner if known_id(owner) else false())
    if ip_prefix:
        conditions.append(ApiRequest.client_ip.startswith(ip_prefix[:MAX_CLIENT_IP], autoescape=True))
    return conditions


def _rows(found: Any) -> list[RequestRow]:
    return [RequestRow(id=row.id, at=row.at, key_id=row.key_id, key_name=row.key_name,
                       owner_id=row.owner_id, owner_name=owner_name, method=row.method, path=row.path, status=row.status,
                       client_ip=row.client_ip, duration_ms=row.duration_ms) for row, owner_name in found]


_WITH_OWNER = select(ApiRequest, User.name).outerjoin(User, User.id == ApiRequest.owner_id)


def _query(conditions: list[Any]) -> Any:
    return _WITH_OWNER.where(*conditions).order_by(ApiRequest.at.desc(), ApiRequest.id.desc())


def page(db: Session, actor: User, *, key_id: int | None = None, owner: int | str | None = None,
         ip_prefix: str | None = None, page: int = 1) -> Page:
    """One page of the log, the newest first, filtered (see _conditions); for the admins
    of the instance only (Forbidden otherwise). A key that does not exist (any more) has no rows."""
    require_admin(actor, LOG_FORBIDDEN)
    conditions = _conditions(key_id, owner, ip_prefix)
    total = db.scalar(select(func.count()).select_from(ApiRequest).where(*conditions)) or 0
    shown, pages = shown_page(total, page)
    found = db.execute(_query(conditions).limit(PAGE_SIZE).offset((shown - 1) * PAGE_SIZE))
    return Page(items=_rows(found), total=total, page=shown, pages=pages)


def by_number(db: Session, numbers: Sequence[int]) -> list[RequestRow]:
    """These requests, the oldest first (logship.rows and log_rotation: no person asks)."""
    return _rows(db.execute(_WITH_OWNER.where(ApiRequest.id.in_(numbers)).order_by(ApiRequest.id)))


def every_row(db: Session, actor: User, *, key_id: int | None = None, owner: int | str | None = None,
              ip_prefix: str | None = None) -> Iterator[RequestRow]:
    """Every request the filters match, the newest first, read in batches (the download)."""
    require_admin(actor, LOG_FORBIDDEN)
    for batch in db.execute(_query(_conditions(key_id, owner, ip_prefix)).execution_options(yield_per=500)
                            ).partitions():
        yield from _rows(batch)
