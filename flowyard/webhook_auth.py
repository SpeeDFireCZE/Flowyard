# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a webhook's caller proves itself (plan 40; spec 2026-12-05 webhook auth): No, Token (plan 28: Flowyard's
token in Authorization: Bearer), User and password (Authorization: Basic with a credential of the kind basic) or
Signature (an HMAC of the raw body, with a credential of the kind secret, in a header the step names).

Everything here compares in constant time and imports nothing of the web or the runs."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from typing import Any

from .i18n_keys import N_

AUTHS = {"none": N_("No#a webhook's caller"), "token": N_("Token"), "basic": N_("User and password"),
         "hmac": N_("Signature")}
ALGORITHMS = {"sha256": N_("SHA-256"), "sha1": N_("SHA-1"), "sha512": N_("SHA-512")}
ENCODINGS = {"hex": N_("Hex"), "base64": N_("Base64")}
SLOTS = {"basic": "basic", "hmac": "signature"}  # the step's credential slot for each
DEFAULT_HEADER = "X-Signature-256"
NO_CALLER = N_("Choose the credential the caller proves itself with.")
NO_HEADER_NAME = N_("A header's name has letters, digits and dashes, no spaces.")
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,100}")
MAX_HEADER = 1024


def method_of(params: dict[str, Any] | None) -> str:
    """The step's way."""
    chosen = params.get("auth") if isinstance(params, dict) else None
    return chosen if isinstance(chosen, str) and chosen in AUTHS else "none"


def credential_of(node: dict[str, Any]) -> Any:
    """The credential chosen for the step's way (Basic or Signature), or None."""
    slot = SLOTS.get(method_of(node.get("params")))
    return (node.get("credentials") or {}).get(slot) if slot else None


def unfinished(node: dict[str, Any]) -> list[tuple[str, str]]:
    """(field, sentence): Basic or Signature without its credential, or with a header nobody can send, cannot run in
    production."""
    method = method_of(node.get("params"))
    missing = [(SLOTS[method], NO_CALLER)] if method in SLOTS and credential_of(node) is None else []
    if method == "hmac" and not HEADER_NAME.fullmatch(signature_header(node["params"])):
        missing.append(("signature_header", NO_HEADER_NAME))
    return missing


def basic_ok(values: Any, header: str | None) -> bool:
    """Whether Authorization: Basic carries the credential's user and password."""
    scheme, _, encoded = (header or "").strip().partition(" ")
    if scheme.lower() != "basic" or not encoded or len(encoded) > MAX_HEADER:
        return False
    try:
        user, sep, password = base64.b64decode(encoded.strip(), validate=True).decode("utf-8").partition(":")
    except ValueError:  # no Base64, or no UTF-8
        return False
    same_user = hmac.compare_digest(user.encode(), str(values.get("user") or "").encode())
    same_password = hmac.compare_digest(password.encode(), str(values.get("password") or "").encode())
    return bool(sep) and bool(values.get("user")) and same_user and same_password


def signature_header(params: dict[str, Any]) -> str:
    return str(params.get("signature_header") or DEFAULT_HEADER).strip()


def _mac(secret: str, raw: Any, algorithm: str) -> bytes:
    """The HMAC of the body: bytes, or a file read piece by piece (a body kept on disk is never in memory whole)."""
    mac = hmac.new(secret.encode(), digestmod=getattr(hashlib, algorithm))
    if isinstance(raw, (bytes, bytearray)):
        mac.update(raw)
    else:
        raw.seek(0)
        while piece := raw.read(2**20):
            mac.update(piece)
    return mac.digest()


def signature_ok(values: Any, params: dict[str, Any], headers: Any, raw: Any) -> bool:
    """Whether the step's header carries the HMAC of `raw` (bytes or a readable file) with the credential's secret,
    as the step says it is written (algorithm, hex or Base64, an optional prefix such as sha256=)."""
    secret = str(values.get("secret") or "")
    given = (headers.get(signature_header(params)) or "").strip()
    if not secret or not given or len(given) > MAX_HEADER:
        return False
    prefix = str(params.get("signature_prefix") or "")
    if prefix:
        if not given.lower().startswith(prefix.lower()):
            return False
        given = given[len(prefix):]
    algorithm = params.get("signature_algorithm") if params.get("signature_algorithm") in ALGORITHMS else "sha256"
    mac = _mac(secret, raw, algorithm)
    if params.get("signature_encoding") == "base64":
        expected = base64.b64encode(mac).decode()
    else:
        expected, given = mac.hex(), given.lower()
    try:
        return hmac.compare_digest(expected.encode("ascii"), given.encode("ascii"))
    except UnicodeEncodeError:
        return False
