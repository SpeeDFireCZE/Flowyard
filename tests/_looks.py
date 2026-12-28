# SPDX-License-Identifier: AGPL-3.0-or-later
"""One pass of a poller (flowyard/runs/pollers.py) for the tests: what the server's thread does, its looks waited for."""
from __future__ import annotations

from sqlalchemy import select

from flowyard.models import Execution


def one_round(poller, now):
    """The ids of the runs queued while the pass went: its own, and those of another one that goes at the same moment."""
    def ids():
        with poller.database.session() as db:
            return set(db.scalars(select(Execution.id)))

    before = ids()
    for look in poller.round(now):
        look.join(60)
        assert not look.is_alive(), "a look did not end"
    return sorted(ids() - before)
