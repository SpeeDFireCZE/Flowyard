# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who an API key is (design of users and API keys, R7, R12, R13): SessionMiddleware calls
resolve() for every request with `Authorization: Bearer`, and base.require_principal() answers
from the result.

Only the Bearer header carries a key, never the address: an address ends up in proxy logs, in the
browser's history and in links passed on. Another scheme (a reverse proxy's Basic sign-in) is no
key, and the request goes on with its session cookie.

The checks run at every request, in this order: the key exists (else "invalid"); it is enabled and,
for a personal key, its account exists and is enabled (else "disabled"); the account may have keys
of its own (else "key_not_allowed", R13). "missing", "invalid" and "disabled" get one and the same
401, so nobody learns which keys exist; "key_not_allowed" is 403. A refused key that exists still
comes back with `key`, for the log of API requests."""
# Adapted from Jellyscope (jellyscope/api.py: token_from_header and verify_token, same author).
from __future__ import annotations

import dataclasses
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import api_keys, key_selection
from ..models import ApiKey, User
from ..principals import ServiceKeyViewer

BEARER = "bearer"
# Longer than any key Flowyard makes: such a value is no key, and is not looked up.
MAX_TOKEN_LENGTH = 200

Refusal = Literal["missing", "invalid", "disabled", "key_not_allowed"]


@dataclasses.dataclass(frozen=True)
class KeyResolution:
    """Who the key is (None when refused), the key when it exists, and why it was refused."""

    principal: User | ServiceKeyViewer | None
    key: ApiKey | None
    error: Refusal | None


def is_bearer(header_value: str) -> bool:
    """Whether an Authorization header names the Bearer scheme (in any case), with or without a key."""
    parts = header_value.split(None, 1)
    return bool(parts) and parts[0].lower() == BEARER


def token_of(header_value: str | None) -> str:
    """The key of `Authorization: Bearer <key>`; "" when there is none or the scheme is another."""
    if not header_value or not is_bearer(header_value):
        return ""
    parts = header_value.split(None, 1)
    return parts[1].strip() if len(parts) == 2 else ""


def resolve(db: Session, header_value: str | None) -> KeyResolution:
    """The key of the Authorization header and who it reads as: its owner (a User, whose rights the
    domain reads) or a ServiceKeyViewer. Writes nothing."""
    token = token_of(header_value)
    if not token:
        return KeyResolution(None, None, "missing")
    if len(token) > MAX_TOKEN_LENGTH or any(char.isspace() for char in token):
        return KeyResolution(None, None, "invalid")
    key = db.scalar(select(ApiKey).where(ApiKey.token_hash == api_keys.fingerprint(token)))
    if key is None:
        return KeyResolution(None, None, "invalid")
    if key.disabled_at is not None:
        return KeyResolution(None, key, "disabled")
    if key.kind == "service":
        return KeyResolution(ServiceKeyViewer(key.id, key.name, api_keys.scopes_of(key),
                                              key_selection.limit_of(db, key)), key, None)
    owner = db.get(User, key.user_id) if key.kind == "personal" and key.user_id is not None else None
    if owner is None or owner.disabled:
        return KeyResolution(None, key, "disabled")
    if not api_keys.may_own_keys(db, owner):
        return KeyResolution(None, key, "key_not_allowed")
    return KeyResolution(owner, key, None)
