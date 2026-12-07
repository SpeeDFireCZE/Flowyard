# SPDX-License-Identifier: AGPL-3.0-or-later
"""That a person sends a form (plan 44; the owner, 4. 12.: the form's author chooses one of two):

- **check**: a proof of work in the visitor's browser, with no other service. The page gets a challenge
  "<expires>.<random>" signed by Flowyard (HMAC of the instance's secret key); static/js/form.js finds a number
  whose SHA-256 of "<challenge>:<number>" begins with POW_BITS zero bits and sends it. The server checks the
  signature, the time, the bits, and that the challenge was not used before (kept in this process until it
  expires: one Flowyard process takes the forms).
- **turnstile**: Cloudflare Turnstile. The page shows its widget (its script from challenges.cloudflare.com); the
  answer is checked at Cloudflare with the form's secret key (a credential of the kind secret)."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from ..i18n_keys import N_
from ..net import client as http
from ..net.client import RequestFailed

POW_BITS = 18  # about a quarter of a million hashes: a second or two in a browser
VALID_SECONDS = 30 * 60
MAX_NONCE = 16
TURNSTILE_SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js"
TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_HOST = "https://challenges.cloudflare.com"
NOT_A_PERSON = N_("The form could not check that a person sends it. Wait for the check to finish (it needs "
                  "JavaScript) and send it again.")
NO_SITE_KEY = N_("Enter Turnstile's site key.")
NO_SECRET = N_("Choose the credential with Turnstile's secret key.")

_used: dict[str, float] = {}  # challenge -> when it expires
_lock = threading.Lock()


def forget() -> None:
    """For the tests: no challenge was used."""
    with _lock:
        _used.clear()


def _sign(key: str, challenge: str, place: str) -> str:
    """Signed for one form (`place`: its environment and path): a check solved on one form is no use on another
    (review of the night, minor)."""
    return hmac.new(key.encode(), f"form-check:{place}:{challenge}".encode(), hashlib.sha256).hexdigest()


def _enough(text: str, bits: int) -> bool:
    return int.from_bytes(hashlib.sha256(text.encode()).digest(), "big") >> (256 - bits) == 0


def challenge(key: str, place: str) -> dict[str, Any]:
    made = f"{int(time.time()) + VALID_SECONDS}.{secrets.token_urlsafe(16)}"
    return {"challenge": made, "signature": _sign(key, made, place), "bits": POW_BITS}


def solved(key: str, challenge_text: Any, signature: Any, nonce: Any, place: str) -> bool:
    """Whether the send carries a solution of a challenge Flowyard made, in time, used for the first time."""
    if not all(isinstance(one, str) for one in (challenge_text, signature, nonce)):
        return False
    if not nonce.isdigit() or len(nonce) > MAX_NONCE or len(challenge_text) > 100:
        return False
    if not hmac.compare_digest(signature.encode(), _sign(key, challenge_text, place).encode()):
        return False
    expires, _, _rest = challenge_text.partition(".")
    now = time.time()
    if not expires.isdigit() or int(expires) < now or not _enough(f"{challenge_text}:{nonce}", POW_BITS):
        return False
    with _lock:
        for old in [one for one, until in _used.items() if until < now]:
            del _used[old]
        if challenge_text in _used:
            return False
        _used[challenge_text] = int(expires)
    return True


def _send(*args: Any, **kwargs: Any) -> Any:
    return http.send(*args, **kwargs)


def turnstile_ok(secret: str, answer: Any, remote_ip: str | None) -> bool:
    """Whether Cloudflare says the widget's answer is good (a failure to ask is a no)."""
    if not isinstance(answer, str) or not answer or len(answer) > 4096 or not secret:
        return False

    def no_file(*_args: Any) -> Any:
        raise RequestFailed("file")

    data = {"secret": secret, "response": answer, **({"remoteip": remote_ip} if remote_ip else {})}
    try:
        found = _send("POST", TURNSTILE_VERIFY, params=[], headers=[], data=data, timeout=10, allowed=[],
                      form="json", to_file=no_file)
    except RequestFailed:
        return False
    return found.status == 200 and isinstance(found.body, dict) and found.body.get("success") is True
