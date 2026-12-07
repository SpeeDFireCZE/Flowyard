# SPDX-License-Identifier: AGPL-3.0-or-later
"""Password hashing and e-mail normalization (flowyard.accounts)."""
from flowyard import accounts


def test_hash_is_argon2id():
    assert accounts.hash_password("correct horse").startswith("$argon2id$")


def test_verify_right_wrong_and_missing():
    stored = accounts.hash_password("correct horse")
    assert accounts.verify_password("correct horse", stored) is True
    assert accounts.verify_password("wrong horse", stored) is False
    assert accounts.verify_password("x", None) is False
    assert accounts.verify_password("x", "garbage") is False


def test_needs_rehash_for_weaker_parameters():
    from argon2 import PasswordHasher

    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("pw-long-enough")
    assert accounts.needs_rehash(weak) is True
    assert accounts.needs_rehash(accounts.hash_password("pw-long-enough")) is False


def test_password_problem_keys():
    assert accounts.password_problem("x" * 7) == "Password must have at least {min} characters."
    assert accounts.password_problem("x" * 1025) == "Password is too long."
    assert accounts.password_problem("x" * 8) is None
    assert accounts.password_problem("x" * 1024) is None
    assert (accounts.MIN_PASSWORD_LENGTH, accounts.MAX_PASSWORD_LENGTH) == (8, 1024)


def test_normalize_email():
    assert accounts.normalize_email("  Ann@Example.COM ") == "ann@example.com"


def test_control_characters_rejected_in_email_and_name():
    assert accounts.email_problem("a\x01b@example.com") is not None
    assert accounts.email_problem("ab@example.com\x7f") is not None
    assert accounts.name_problem("Ann\x00") is not None
    assert accounts.name_problem("Ann Smith") is None
