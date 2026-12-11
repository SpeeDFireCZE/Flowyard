# SPDX-License-Identifier: AGPL-3.0-or-later
"""A backup encrypted with a password before it leaves (plan 77): AES-256-GCM, its key from the password by scrypt
(a salt of its own each time). The file is MAGIC, the salt, the nonce, the encrypted bytes and the tag; both ways
stream, and a decryption is kept only once its tag holds (a wrong password, or a file changed, leaves nothing)."""
from __future__ import annotations

import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from ..i18n_keys import N_
from . import CHUNK, PlaceFailed

MAGIC = b"FYBK1\n"
SALT, NONCE, TAG = 16, 12, 16
WRONG_PASSWORD = N_("The backup does not open with the backups' password: it was made with another one, or it was "
                    "changed.")


def _key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(password.encode())


def is_encrypted(path: Path) -> bool:
    with open(path, "rb") as source:
        return source.read(len(MAGIC)) == MAGIC


def encrypt(source: Path, target: Path, password: str) -> None:
    salt, nonce = os.urandom(SALT), os.urandom(NONCE)
    encryptor = Cipher(algorithms.AES(_key(password, salt)), modes.GCM(nonce)).encryptor()
    with open(source, "rb") as given, open(target, "wb") as made:
        made.write(MAGIC + salt + nonce)
        while piece := given.read(CHUNK):
            made.write(encryptor.update(piece))
        made.write(encryptor.finalize() + encryptor.tag)


def decrypt(source: Path, target: Path, password: str) -> None:
    size = source.stat().st_size
    with open(source, "rb") as given:
        head = given.read(len(MAGIC) + SALT + NONCE)
        if not head.startswith(MAGIC) or size < len(head) + TAG:
            raise PlaceFailed(WRONG_PASSWORD)
        salt, nonce = head[len(MAGIC):len(MAGIC) + SALT], head[len(MAGIC) + SALT:]
        given.seek(size - TAG)
        tag = given.read(TAG)
        given.seek(len(head))
        decryptor = Cipher(algorithms.AES(_key(password, salt)), modes.GCM(nonce, tag)).decryptor()
        left = size - len(head) - TAG
        try:
            with open(target, "wb") as made:
                while left > 0:
                    piece = given.read(min(CHUNK, left))
                    left -= len(piece)
                    made.write(decryptor.update(piece))
                decryptor.finalize()
        except InvalidTag:
            target.unlink(missing_ok=True)
            raise PlaceFailed(WRONG_PASSWORD) from None
