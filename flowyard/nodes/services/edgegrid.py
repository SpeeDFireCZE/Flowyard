# SPDX-License-Identifier: AGPL-3.0-or-later
"""Akamai's EdgeGrid signing (EG1-HMAC-SHA256; plan 37), written from Akamai's public description of it, no library:
the signing key is HMAC-SHA256 of the timestamp with the client secret; the data signed are the method, scheme,
host, path with its query, the canonical headers (none here), the SHA-256 of a POST's body (its first MAX_BODY
bytes) and the authorization header without its signature, joined by tabs."""
from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import UTC, datetime
from urllib.parse import urlsplit

MAX_BODY = 131072
SCHEME = "EG1-HMAC-SHA256"


def timestamp(now: datetime) -> str:
    return now.astimezone(UTC).strftime("%Y%m%dT%H:%M:%S+0000")


def _hmac(key: bytes, data: str) -> str:
    return base64.b64encode(hmac.new(key, data.encode(), hashlib.sha256).digest()).decode()


def authorization(*, method: str, url: str, body: bytes, client_token: str, client_secret: str, access_token: str,
                  timestamp: str, nonce: str) -> str:  # noqa: A002 - Akamai's word
    """The Authorization header's value of one request."""
    parts = urlsplit(url)
    unsigned = (f"{SCHEME} client_token={client_token};access_token={access_token};timestamp={timestamp};"
                f"nonce={nonce};")
    content = ""
    if method.upper() == "POST" and body:
        content = base64.b64encode(hashlib.sha256(body[:MAX_BODY]).digest()).decode()
    data = "\t".join([method.upper(), parts.scheme, parts.netloc,
                      parts.path + (f"?{parts.query}" if parts.query else ""), "", content, unsigned])
    key = _hmac(client_secret.encode(), timestamp).encode()
    return unsigned + f"signature={_hmac(key, data)}"
