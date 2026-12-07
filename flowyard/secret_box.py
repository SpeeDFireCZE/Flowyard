# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption of secrets stored in the database (credentials, settings such as passwords).

Stored form: "v1:<key id>:<Fernet token>". The key id (first 8 hex characters of the
key's SHA-256) tells which key wrote a value, so keys can be rotated: the newest key
encrypts, all listed keys can decrypt."""
from __future__ import annotations

import hashlib
from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

FORMAT_VERSION = "v1"


class SecretBoxError(Exception):
    """A stored value cannot be decrypted (wrong key, damaged or not encrypted)."""


class SecretBox:
    def __init__(self, keys: Sequence[str]) -> None:
        if not keys:
            raise ValueError("SecretBox needs at least one key")
        self._current_id = self.key_id(keys[0])
        self._fernet = MultiFernet([Fernet(key.encode()) for key in keys])

    @staticmethod
    def key_id(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()[:8]

    def encrypt(self, plaintext: str) -> str:
        token = self._fernet.encrypt(plaintext.encode()).decode()
        return f"{FORMAT_VERSION}:{self._current_id}:{token}"

    def decrypt(self, stored: str) -> str:
        version, _, rest = stored.partition(":")
        _key_id, _, token = rest.partition(":")
        if version != FORMAT_VERSION or not token:
            raise SecretBoxError("not an encrypted value")
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            raise SecretBoxError("cannot decrypt: wrong key or damaged value") from None
