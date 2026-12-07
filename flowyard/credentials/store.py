# SPDX-License-Identifier: AGPL-3.0-or-later
"""The store of credentials' values (spec 2026-11-29-flowyard-credentials-design.md; the 0.1 design: one
interface, so an external vault can come later). Every value of a credential goes through put, get,
is_set, names and delete, by credential and environment ("production" or "uat"); nothing else reads the
columns. The internal store keeps a JSON object of the values encrypted with the instance's key
(secret_box: the key's id rides along, so keys rotate)."""
from __future__ import annotations

import json
from typing import Any

from ..models import CREDENTIAL_ENVIRONMENTS, Credential
from ..secret_box import SecretBox

COLUMNS = {"production": "production_values", "uat": "uat_values"}


def _column(environment: str) -> str:
    if environment not in CREDENTIAL_ENVIRONMENTS:
        raise ValueError(f"unknown environment {environment!r}")
    return COLUMNS[environment]


def put(db: Any, box: SecretBox, credential: Credential, environment: str, values: dict[str, str]) -> None:
    """Keep `values` (names to texts) of the environment, encrypted."""
    setattr(credential, _column(environment), box.encrypt(json.dumps(values, ensure_ascii=False)))


def get(box: SecretBox, credential: Credential, environment: str) -> dict[str, str] | None:
    """The values of the environment, decrypted (None: none set); only the run and the store read them."""
    stored = getattr(credential, _column(environment))
    return None if stored is None else json.loads(box.decrypt(stored))


def is_set(credential: Credential, environment: str) -> bool:
    return getattr(credential, _column(environment)) is not None


def names(box: SecretBox, credential: Credential, environment: str) -> list[str]:
    """Which values are set (their names, never the values): what a manager sees; an empty one is none."""
    return sorted(name for name, value in (get(box, credential, environment) or {}).items() if value)


def delete(credential: Credential, environment: str) -> None:
    setattr(credential, _column(environment), None)
