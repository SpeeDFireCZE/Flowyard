# SPDX-License-Identifier: AGPL-3.0-or-later
"""A connection to the mailbox of a credential of the kind `imap` (spec 2026-11-29-flowyard-email-trigger-design.md;
plan 23, Task 1): to the address the guard checked (plan 22), TLS from the start, STARTTLS or none, the
credential's host the name TLS checks; signed in with its user and password (LOGIN in ASCII, AUTHENTICATE
PLAIN in UTF-8 otherwise), its capabilities read again after sign-in (servers name MOVE only then). A Budget
bounds what the server may send and for how long (review of plan 23, I4): a server that drips or sends more
than it said ends the connection."""
from __future__ import annotations

import contextlib
import imaplib
import socket
import ssl
import time
from collections.abc import Callable
from typing import Any

from ...engine import StepFailed
from ...i18n_keys import N_
from ...net.connect import checked_address
from ...net.guard import BlockedTarget
from . import REFUSED, failure, port_of

NOT_ASCII = N_("The server takes only a user and password in ASCII.")
TOO_LONG = N_("The mailbox did not answer in time.")
TOO_MUCH = N_("The mailbox sent more than a look reads.")


class Budget:
    """What one connection may take: until `deadline` (time.monotonic()), at most `left` bytes, at most
    `literal` bytes of one mail; `stopping`: the server is stopping."""

    def __init__(self, seconds: float, left: int, literal: int, stopping: Callable[[], bool] = lambda: False) -> None:
        self.deadline, self.left, self.literal, self.stopping = time.monotonic() + seconds, left, literal, stopping

    def over(self) -> bool:
        return time.monotonic() >= self.deadline or self.stopping()

    def take(self, size: int, sock: Any) -> None:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0 or self.stopping():
            raise StepFailed(TOO_LONG)
        if size > self.left:
            raise StepFailed(TOO_MUCH)
        self.left -= size
        with contextlib.suppress(OSError):
            sock.settimeout(max(0.05, min(remaining, sock.gettimeout() or remaining)))


class _Watched:
    """imaplib's reading of the server, within a Budget: each line and literal counted, the time checked."""

    budget: Budget | None = None

    def _timed(self, reading: Callable[[], bytes]) -> bytes:
        try:
            return reading()
        except TimeoutError:  # the socket's time was the budget's
            if self.budget is not None and self.budget.over():
                raise StepFailed(TOO_LONG) from None
            raise

    def read(self, size: int) -> bytes:
        if self.budget is not None:
            if size > self.budget.literal:
                raise StepFailed(TOO_MUCH)
            self.budget.take(size, self.sock)  # type: ignore[attr-defined]
        return self._timed(lambda: super(_Watched, self).read(size))  # type: ignore[misc]

    def readline(self) -> bytes:
        if self.budget is not None:
            self.budget.take(0, self.sock)  # type: ignore[attr-defined]
        line = self._timed(lambda: super(_Watched, self).readline())  # type: ignore[misc]
        if self.budget is not None:
            self.budget.take(len(line), self.sock)  # type: ignore[attr-defined]
        return line


class _Pinned(_Watched, imaplib.IMAP4):
    def __init__(self, host: str, port: int, pinned: str, timeout: float, budget: Budget | None) -> None:
        self._pinned, self.budget = pinned, budget
        super().__init__(host, port, timeout)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        return socket.create_connection((self._pinned, self.port), timeout)


class _PinnedTls(_Watched, imaplib.IMAP4_SSL):
    def __init__(self, host: str, port: int, pinned: str, timeout: float, budget: Budget | None) -> None:
        self._pinned, self.budget = pinned, budget
        super().__init__(host, port, ssl_context=ssl.create_default_context(), timeout=timeout)

    def _create_socket(self, timeout: float | None) -> socket.socket:
        sock = socket.create_connection((self._pinned, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def _sign_in(client: imaplib.IMAP4, user: str, password: str) -> None:
    if (user + password).isascii():
        client.login(user, password)
    elif "AUTH=PLAIN" in client.capabilities:
        client.authenticate("PLAIN", lambda _challenge: f"\0{user}\0{password}".encode("utf-8"))
    else:
        raise StepFailed(NOT_ASCII)
    typ, data = client.capability()  # read again: MOVE and UIDPLUS come after sign-in
    if typ == "OK" and data and isinstance(data[-1], bytes):
        client.capabilities = tuple(data[-1].decode("ascii", "replace").upper().split())


def connect(values: dict[str, Any], allowed: list[str], timeout: float, budget: Budget | None = None) -> imaplib.IMAP4:
    """Signed in to the mailbox of `values`; StepFailed when the guard refuses its host or the server says no."""
    security = values.get("security") or "tls"
    port = port_of(values, 993 if security == "tls" else 143)
    try:
        pinned = checked_address(values["host"], port, allowed)
    except BlockedTarget as blocked:
        raise StepFailed(REFUSED, detail=str(blocked)[:300]) from None
    client: imaplib.IMAP4 | None = None
    try:
        if security == "tls":
            client = _PinnedTls(values["host"], port, pinned, timeout, budget)
        else:
            client = _Pinned(values["host"], port, pinned, timeout, budget)
            if security == "starttls":
                client.starttls(ssl_context=ssl.create_default_context())
        _sign_in(client, values.get("user", ""), values.get("password", ""))
        return client
    except (imaplib.IMAP4.error, OSError, EOFError, StepFailed) as error:
        if client is not None:
            with contextlib.suppress(OSError):  # a failed STARTTLS leaves no socket to close
                client.shutdown()
        if isinstance(error, StepFailed):
            raise
        raise failure(error) from None
