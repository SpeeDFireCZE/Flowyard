# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of services (spec 2026-11-29-flowyard-services-design.md; plan 22): each connects to the host its
credential names, through the guard (net/guard.py), by the run's clock."""
from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from typing import Any

from ...credentials.runtime import MAX_SAID, mask, secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ...net.client import MESSAGES
from ...net.guard import BlockedTarget, checked_address
from ...net.held import Held
from ...whole_numbers import whole
from ..base import TRANSFER_TOO_LONG
from ..values import text

FAILED = N_("The service answered with an error: {detail}")
MAX_SECONDS = 60


def seconds_left(ctx: Any) -> float:
    """How long a service may be silent: at most a minute, and never past the run's deadline."""
    return ctx.seconds(MAX_SECONDS)


@contextlib.contextmanager
def connected(ctx: Any, values: Any, errors: tuple[type[BaseException], ...], too_long: str = TRANSFER_TOO_LONG,
              most: tuple[int, StepFailed] | None = None) -> Iterator[Held]:
    """What a step does over the connections of a library, each given to `held`: they end with the run's time and its
    Cancel, and with the block. `errors`: how the library fails, said in the service's words. `most`: the bytes an answer
    may have, and what is said of a longer one."""
    with Held(ctx.run.deadline, ctx.run.cancelled, most[0] if most else None) as held:
        try:
            yield held
        except errors as error:
            if held.flooded and most:
                raise most[1] from None
            over = held.cut or time.monotonic() > ctx.run.deadline  # the library's own wait, no longer than the run's rest
            raise (StepFailed(too_long) if over else failure(error, values)) from None


def address(ctx: Any, host: str, port: int, *, resolved: str | None = None) -> str:
    """The checked address of the service's host (StepFailed when the guard refuses it); `resolved`: the address
    it already has, checked for another port (FTP's data connection) without asking the name again."""
    return allowed_address(host, port, ctx.run.allowed_hosts, resolved)


def allowed_address(host: str, port: int, allowed: list[str], resolved: str | None = None) -> str:
    try:
        return checked_address(host, port, allowed, None if resolved is None else lambda _host, _port: [resolved])
    except BlockedTarget as blocked:
        raise StepFailed(MESSAGES["blocked"], **blocked.said()) from None


def words(said: str, values: Any) -> str:
    """What a service said, without the secrets of the credential `values`: hidden before it is cut, a part of one is found
    no more (audit of 24. 12. 2026)."""
    return cut(mask(said, secrets_of(values)), MAX_SAID)


def failure(error: BaseException, values: Any) -> StepFailed:
    """A connection or a transfer that failed, in the service's words: the kind of error and what it says."""
    return StepFailed(FAILED, detail=words(f"{type(error).__name__}: {error}", values))


def refusal(answer: Any, values: Any, *fields: str) -> str:
    """Why a service refused a call, in its own words: the first of `fields` its answer holds (a text, or an object with a
    `message`), else the status with what else it said - a page of a proxy, a plain "error code: 1015"."""
    found = next((answer.fields[name] for name in fields if answer.fields.get(name)), None)
    found = found.get("message") if isinstance(found, dict) else found
    if found:
        return words(text(found), values)
    said = " ".join(answer.body.split()) if isinstance(answer.body, str) else ""
    return words(f"HTTP {answer.status}" + (f": {said}" if said else ""), values)


def port_of(values: dict[str, str], default: int) -> int:
    return whole(values.get("port"), 1, 65535) or default
