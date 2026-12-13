# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the X-Forwarded-* headers of a request say, for a request that came from a trusted proxy
(web/__init__.py, SecurityMiddleware). Every line of a header counts, in order: a proxy may add a line of its own after
whatever the client sent (HAProxy's option forwardfor), and reading the first line only let a client choose its own
address (security audit of 12. 12. 2026: no sign-in throttle held, and the audit log said what the client liked)."""
from __future__ import annotations

from starlette.datastructures import Headers


def _values(headers: Headers, name: str) -> list[str]:
    return [one.strip() for line in headers.getlist(name) for one in line.split(",") if one.strip()]


def said(headers: Headers) -> tuple[str, str, list[str]]:
    """(the scheme, the host, the addresses the request went through, the client's first): the scheme and the host as
    last said, which is the nearest proxy's word; "" for one not said."""
    proto = (_values(headers, "x-forwarded-proto") or [""])[-1].lower()
    host = (_values(headers, "x-forwarded-host") or [""])[-1]
    return proto, host, _values(headers, "x-forwarded-for")
