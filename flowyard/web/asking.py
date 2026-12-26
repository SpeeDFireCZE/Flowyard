# SPDX-License-Identifier: AGPL-3.0-or-later
"""Requests that take their time while a person waits: those that ask somebody else's server (a vault, an OAuth2 provider,
a service that lists its choices, a step being tried), often the person's own, which may answer as slowly as it likes; and
those that compile the code of a workflow, each in a process of its own. Each holds a thread of the server until it is
done; a few at once for an account, and never all the threads for all of them, or one member stops everybody's pages
(audit of 24. 12. 2026)."""
from __future__ import annotations

import contextlib
import threading
from collections import Counter
from collections.abc import Iterator

from fastapi import Depends, Request

from ..i18n_keys import N_
from ..models import User
from .base import TooMany, require_user

EACH, ALL = 4, 20  # of the forty threads a server answers with
TOO_MANY = N_("Too many questions to other servers at once. Wait for the ones under way, then try again.")


TOO_MANY_CHECKS = N_("Too many checks at once. Try again in a moment.")


class Asking:
    """How many are under way in one instance (app.state.asking, app.state.checking)."""

    def __init__(self) -> None:
        self._lock, self._by = threading.Lock(), Counter()

    def begin(self, user_id: int) -> bool:
        with self._lock:
            if self._by[user_id] >= EACH or self._by.total() >= ALL:
                return False
            self._by[user_id] += 1
            return True

    def end(self, user_id: int) -> None:
        with self._lock:
            self._by[user_id] -= 1
            if not self._by[user_id]:
                del self._by[user_id]

    @contextlib.contextmanager
    def turn(self, user_id: int, refusal: str) -> Iterator[None]:
        if not self.begin(user_id):
            raise TooMany(refusal)
        try:
            yield
        finally:
            self.end(user_id)


def _asks_outside(request: Request, user: User = Depends(require_user)) -> Iterator[None]:
    with request.app.state.asking.turn(user.id, TOO_MANY):
        yield


def _checks_code(request: Request, user: User = Depends(require_user)) -> Iterator[None]:
    with request.app.state.checking.turn(user.id, TOO_MANY_CHECKS):
        yield


ASKS = Depends(_asks_outside, scope="function")  # of every route that asks outside for a person
CHECKS = Depends(_checks_code, scope="function")  # and of every one that looks at the code in a workflow
