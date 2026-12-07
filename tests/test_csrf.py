# SPDX-License-Identifier: AGPL-3.0-or-later
"""CSRF tokens bound to a session, or before sign-in to the random flowyard_csrf cookie."""
from flowyard.web.csrf import CsrfSigner

SIGNER = CsrfSigner("k" * 40)


def test_session_token_valid_only_for_its_session():
    token = SIGNER.issue_for_session("session-a")
    assert SIGNER.verify_session(token, "session-a") is True
    assert SIGNER.verify_session(token, "session-b") is False


def test_pre_session_token_valid_only_for_its_cookie():
    token = SIGNER.issue_before_sign_in("cookie-a")
    assert SIGNER.verify_before_sign_in(token, "cookie-a") is True
    assert SIGNER.verify_before_sign_in(token, "cookie-b") is False


def test_tokens_of_one_purpose_do_not_work_for_the_other():
    # GET /login hands out a token for any cookie value the browser chooses; it must never
    # double as the token of a session with the same identifier.
    assert SIGNER.verify_session(SIGNER.issue_before_sign_in("same-value"), "same-value") is False
    assert SIGNER.verify_before_sign_in(SIGNER.issue_for_session("same-value"), "same-value") is False


def test_other_secret_or_garbage_rejected():
    token = SIGNER.issue_for_session("session-a")
    assert CsrfSigner("j" * 40).verify_session(token, "session-a") is False
    assert SIGNER.verify_session("", "session-a") is False
    assert SIGNER.verify_session(token, "") is False


def test_non_ascii_token_is_just_invalid():
    assert SIGNER.verify_session("ř" * 64, "session-a") is False
    assert SIGNER.verify_before_sign_in("€", "cookie-a") is False
