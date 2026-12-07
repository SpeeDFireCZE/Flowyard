# SPDX-License-Identifier: AGPL-3.0-or-later
"""A host's name as the HTTP client of runs sends it (review of plan 21): the hosts a credential may go to
are compared in this form, so a name is never one thing to the check and another to the client."""
from __future__ import annotations

import httpx


def ascii_host(name: str) -> str | None:
    """A host as the HTTP client sends it (IDNA 2008 through httpx: faß.de is xn--fa-hia.de, never fass.de);
    None for no host."""
    name = (name or "").strip().rstrip(".")
    if not name or any(sign in name for sign in "/:@?#[]") or " " in name:
        return None
    try:
        return httpx.URL(f"http://{name}/").raw_host.decode("ascii").lower() or None
    except (httpx.InvalidURL, UnicodeError, ValueError):
        return None
