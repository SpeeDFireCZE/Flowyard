# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of services (spec 2026-11-29-flowyard-services-design.md; plan 22): each connects to the host its
credential names, through the guard (net/connect.py), by the run's clock."""
from __future__ import annotations

import time
from typing import Any

from ...engine import StepFailed
from ...i18n_keys import N_
from ...net.connect import checked_address
from ...net.guard import BlockedTarget

REFUSED = N_("The connection was refused: {detail}")
FAILED = N_("The service answered with an error: {detail}")
TRANSFER_TOO_LONG = N_("The transfer did not end in time.")
MAX_SECONDS = 60


def seconds_left(ctx: Any) -> float:
    """How long a connection may take: at most a minute, and never past the run's deadline."""
    return max(1.0, min(MAX_SECONDS, ctx.run.deadline - time.monotonic()))


def address(ctx: Any, host: str, port: int, *, resolved: str | None = None) -> str:
    """The checked address of the service's host (StepFailed when the guard refuses it); `resolved`: the address
    it already has, checked for another port (FTP's data connection) without asking the name again."""
    try:
        return checked_address(host, port, ctx.run.allowed_hosts,
                               resolver=None if resolved is None else lambda _host, _port: [resolved])
    except BlockedTarget as blocked:
        raise StepFailed(REFUSED, detail=str(blocked)[:300]) from None


def failure(error: BaseException) -> StepFailed:
    """A connection or a transfer that failed, in the service's words: the kind of error and what it says."""
    return StepFailed(FAILED, detail=f"{type(error).__name__}: {error}"[:300])


def watch(ctx: Any) -> None:
    """Between the parts of a transfer: StepFailed once the run's time is up or it is cancelled."""
    if time.monotonic() > ctx.run.deadline or ctx.run.cancelled():
        raise StepFailed(TRANSFER_TOO_LONG)


class Watched:
    """A readable stream whose every read first watches the run (review of plan 22): a download goes straight
    into the run's files (their caps, no copy on the way) and an upload is read from them, both stopping on
    time and on Cancel."""

    def __init__(self, stream: Any, ctx: Any) -> None:
        self.stream, self.ctx = stream, ctx

    def read(self, size: int = -1) -> bytes:
        watch(self.ctx)
        return self.stream.read(size)


def port_of(values: dict[str, str], default: int) -> int:
    port = values.get("port") or ""
    return int(port) if port.isdigit() and 1 <= int(port) <= 65535 else default
