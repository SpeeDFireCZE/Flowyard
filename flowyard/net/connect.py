# SPDX-License-Identifier: AGPL-3.0-or-later
"""Connections of the steps of services (spec 2026-11-29-flowyard-services-design.md; plan 22): every one
goes through the guard of HTTP Request (net/guard) - an internal address only when the instance's allowed
hosts list it - and to the address the guard checked, never a second lookup between the check and the
connection (DNS rebinding)."""
from __future__ import annotations

from typing import Any

from .guard import HttpGuard


def checked_address(host: str, port: int, allowed: list[str], *, resolver: Any = None) -> str:
    """The address to connect to for `host`:`port`; BlockedTarget when the guard refuses it."""
    return HttpGuard.from_hosts(allowed, resolver).scope().pin(host, port)
