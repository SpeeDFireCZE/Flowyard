# SPDX-License-Identifier: AGPL-3.0-or-later
"""CSRF tokens for HTML forms.

A signed-in user's form carries a token bound to their session; a form shown before
sign-in carries one bound to the random value of the flowyard_csrf cookie. The two kinds
are signed for different purposes, so a token handed out before sign-in (for any cookie
value the browser chooses) can never pass as the token of a session."""
from __future__ import annotations

import hashlib
import hmac

_SESSION = b"session"
_BEFORE_SIGN_IN = b"before-sign-in"


class CsrfSigner:
    def __init__(self, secret_key: str) -> None:
        self._key = hashlib.sha256(b"flowyard.csrf\x00" + secret_key.encode()).digest()

    def _sign(self, purpose: bytes, binding: str) -> str:
        return hmac.new(self._key, purpose + b"\x00" + binding.encode(), hashlib.sha256).hexdigest()

    def _check(self, purpose: bytes, token: str, binding: str) -> bool:
        # A real token is ASCII hex; anything else is simply wrong (compare_digest would raise).
        if not token or not binding or not token.isascii():
            return False
        return hmac.compare_digest(token, self._sign(purpose, binding))

    def issue_for_session(self, session_id: str) -> str:
        return self._sign(_SESSION, session_id)

    def verify_session(self, token: str, session_id: str) -> bool:
        return self._check(_SESSION, token, session_id)

    def issue_before_sign_in(self, cookie_value: str) -> str:
        return self._sign(_BEFORE_SIGN_IN, cookie_value)

    def verify_before_sign_in(self, token: str, cookie_value: str) -> bool:
        return self._check(_BEFORE_SIGN_IN, token, cookie_value)
