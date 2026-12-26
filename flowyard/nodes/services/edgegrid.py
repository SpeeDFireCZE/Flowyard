# SPDX-License-Identifier: AGPL-3.0-or-later
"""Akamai's EdgeGrid signing (EG1-HMAC-SHA256; plan 37), written from Akamai's public description of it, no library:
the signing key is HMAC-SHA256 of the timestamp with the client secret; the data signed are the method, scheme,
host, path with its query, the canonical headers (none here), the SHA-256 of a POST's body (its first MAX_BODY
bytes) and the authorization header without its signature, joined by tabs."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import uuid
from datetime import UTC, datetime
from typing import Any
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


def signed(values: Any, method: str, url: str, body: bytes, now: datetime) -> tuple[str, str]:
    """The header that signs a request with an Akamai credential; `url` as it is sent (net.client.as_sent)."""
    return "Authorization", authorization(
        method=method, url=url, body=body, client_token=str(values.get("client_token") or ""),
        client_secret=str(values.get("client_secret") or ""), access_token=str(values.get("access_token") or ""),
        timestamp=timestamp(now), nonce=str(uuid.uuid4()))


def signed_call(values: Any, method: str, url: str, body: Any,
                now: datetime) -> tuple[list[tuple[str, str]], io.BytesIO | None]:
    """The headers and the content of a call with the JSON `body` (None: a call without one), signed as signed() does."""
    if body is None:
        return [signed(values, method, url, b"", now)], None
    content = json.dumps(body).encode()
    return [signed(values, method, url, content, now), ("Content-Type", "application/json")], io.BytesIO(content)
