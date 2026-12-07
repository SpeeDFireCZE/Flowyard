# SPDX-License-Identifier: AGPL-3.0-or-later
"""Encryption of secrets at rest."""
import pytest
from cryptography.fernet import Fernet

from flowyard.secret_box import SecretBox, SecretBoxError

KEY_A = Fernet.generate_key().decode()
KEY_B = Fernet.generate_key().decode()


def test_roundtrip_and_format():
    box = SecretBox([KEY_A])
    stored = box.encrypt("top secret")
    assert stored.startswith("v1:" + SecretBox.key_id(KEY_A) + ":")
    assert "top secret" not in stored
    assert box.decrypt(stored) == "top secret"


def test_key_id_is_eight_hex_characters():
    key_id = SecretBox.key_id(KEY_A)
    assert len(key_id) == 8 and int(key_id, 16) >= 0
    assert key_id != SecretBox.key_id(KEY_B)


def test_rotation_reads_old_values():
    old = SecretBox([KEY_A]).encrypt("kept")
    assert SecretBox([KEY_B, KEY_A]).decrypt(old) == "kept"
    assert SecretBox([KEY_B, KEY_A]).encrypt("new").startswith("v1:" + SecretBox.key_id(KEY_B) + ":")


@pytest.mark.parametrize("stored", ["", "plain text", "v1:deadbeef:not-a-token", "v2:x:y"])
def test_bad_values_raise(stored):
    with pytest.raises(SecretBoxError):
        SecretBox([KEY_A]).decrypt(stored)


def test_wrong_key_raises():
    stored = SecretBox([KEY_A]).encrypt("x")
    with pytest.raises(SecretBoxError):
        SecretBox([KEY_B]).decrypt(stored)


def test_needs_a_key():
    with pytest.raises(ValueError):
        SecretBox([])
