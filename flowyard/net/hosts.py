# SPDX-License-Identifier: AGPL-3.0-or-later
"""A host's name as the HTTP client of runs sends it (review of plan 21): the hosts a credential may go to
are compared in this form, so a name is never one thing to the check and another to the client. And whether what an
admin or a form gives as an address of a service is one."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import httpx

# What a host is made of once in ASCII, and nothing else: "203.0.113.9%.corp.example" was a name under *.corp.example to
# every check, and an address to the connection (audit of 24. 12. 2026). A name of Docker or Windows may hold "_".
HOST = re.compile(r"(?=.{1,253}\Z)[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?(\.[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?)*")


def ascii_host(name: str) -> str | None:
    """A host as the HTTP client sends it (IDNA 2008 through httpx: faß.de is xn--fa-hia.de, never fass.de);
    None for no host."""
    name = (name or "").strip().rstrip(".")
    if not name or any(sign in name for sign in "/:@?#[] "):
        return None
    try:
        found = httpx.URL(f"http://{name}/").raw_host.decode("ascii").lower()
    except (httpx.InvalidURL, ValueError):
        return None
    return found if HOST.fullmatch(found) else None


def host_of(address: Any) -> str:
    """The host an address names, as it is written there but in lower case; "" where none can be read."""
    try:
        return urlsplit(str(address or "").strip()).hostname or ""
    except ValueError:  # http://[::1/
        return ""


def host_allowed(host: str, allowed: Iterable[str]) -> bool:
    """Whether a host is one of `allowed`: a name, or *.name for the names under it (never the name itself)."""
    host = ascii_host(host or "") or ""
    return bool(host) and listed(host, allowed)


def listed(host: str, allowed: Iterable[str]) -> bool:
    """`host`, in the form it is kept, among `allowed` however its letters are written there."""
    return any(host.endswith(one[1:].lower()) if one.startswith("*.") else host == one.lower() for one in allowed)


def is_web_address(text: str) -> bool:
    """Whether the text is an address of http or https with a host, and a port, if it names one, that can be one. Kept
    unchecked, "https://vault.example.com:99999" and "http://[::1" broke every page and run that read them (audit of 24.
    12. 2026)."""
    try:
        parts = urlsplit(text)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0 \
            and not any(sign.isspace() for sign in text)
    except ValueError:
        return False
