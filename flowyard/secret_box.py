# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption of secrets stored in the database (credentials, settings such as passwords).

Stored form: "v1:<key id>:<Fernet token>". The key id (first 8 hex characters of the
key's SHA-256) tells which key wrote a value: the instance refuses to start with another
(instance_settings.check_encryption_key)."""
from __future__ import annotations

import hashlib
import math
import time

from cryptography.fernet import Fernet, InvalidToken

FORMAT_VERSION = "v1"


class SecretBoxError(Exception):
    """A stored value cannot be decrypted (wrong key, damaged or not encrypted)."""


class SecretBox:
    encrypted_at = -math.inf  # when this process encrypted something last (time.monotonic): there may be a secret more to hide

    def __init__(self, key: str) -> None:
        self._key_id, self._fernet = self.key_id(key), Fernet(key.encode())

    @staticmethod
    def key_id(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()[:8]

    @staticmethod
    def written_by(stored: str) -> str | None:
        """The id of the key that wrote a stored value; its first letters are enough."""
        version, _, rest = stored.partition(":")
        key_id, colon, _token = rest.partition(":")
        return key_id if version == FORMAT_VERSION and colon else None

    def encrypt(self, plaintext: str) -> str:
        SecretBox.encrypted_at = time.monotonic()
        token = self._fernet.encrypt(plaintext.encode()).decode()
        return f"{FORMAT_VERSION}:{self._key_id}:{token}"

    def decrypt(self, stored: str) -> str:
        version, _, rest = stored.partition(":")
        _key_id, _, token = rest.partition(":")
        if version != FORMAT_VERSION or not token:
            raise SecretBoxError("not an encrypted value")
        try:
            return self._fernet.decrypt(token.encode()).decode()
        except InvalidToken:
            raise SecretBoxError("cannot decrypt: wrong key or damaged value") from None
