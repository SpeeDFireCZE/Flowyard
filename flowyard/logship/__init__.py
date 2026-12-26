# SPDX-License-Identifier: AGPL-3.0-or-later
"""The logs sent on (Settings → Log → Send the log on): the application log since plan 42 (the owner, 3. and 4. 12. 2026:
OpenSearch, Elasticsearch, Logstash), all three with more targets since plan 85 (26. 12.: "e-mail, webhook and so on").

- setting.py: what an admin chose for each log.
- targets.py: one batch sent: to a machine as data, to people as a message.
- feed.py: the thread that takes what waits; the application log's lines, which wait in memory.
- rows.py: the API's log and the audit, read from the database from the place they came to last.

What goes out is masked as the log's page masks it, and what sending itself says is never sent on (no loop)."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from .. import i18n
from ..i18n_keys import N_
from ..models import utcnow
from ..notifications import channels
from . import targets
from .feed import CHANGED, SEEN, STOPPED, Application, Feed
from .rows import Kept
from .setting import AUTHS, EVERY, KINDS, LEVELS, LOGS, MACHINES, Shipping, kept_secret, load, save, secret_key

__all__ = ["AUTHS", "EVERY", "KINDS", "LEVELS", "LOGS", "Feeds", "Shipping", "kept_secret", "load", "save", "secret_key", "test_and_save"]

log = logging.getLogger("flowyard.logship")

WATCH_EVERY = 10.0  # seconds
TEST_TITLE = N_("A test of Flowyard's log")
TEST_LINE = N_("If you read this, the log is sent on here.")


class Feeds:
    """The three logs of a server on their way, each as it is chosen: here, or on another server of the same database, which
    is seen within WATCH_EVERY."""

    def __init__(self, database: Any, settings: Any, box: Any, *, send: Callable[..., Any] | None = None) -> None:
        self.database, self.settings, self.box, self.send = database, settings, box, send
        self.of: dict[str, Feed] = {}  # those that are on
        self._ending: list[Feed] = []  # and those that send their last
        self._alone = threading.Lock()  # two saves at one moment would make two feeds, and the first would go on unseen
        self._stopped = threading.Event()
        self._watch = threading.Thread(target=self._loop, name="flowyard-logs", daemon=True)

    def _made(self, name: str, chosen: Shipping, secret: str | None) -> Feed:
        feed = Application if name == "app" else Kept
        return feed(name, self.database, self.settings, self.box, chosen, secret, send=self.send)

    def _configure(self, name: str, why: str) -> None:
        """The log goes as it is chosen now."""
        before = self.of.get(name)
        with self.database.session() as db:
            chosen, secret = load(db, name), kept_secret(db, self.box, name)
            if (before.chosen, before.secret) == (chosen, secret) if before is not None else not chosen.on:
                return
            until = before.newest(db) if before is not None else None
        if before is not None:
            del self.of[name]
            self._ending = [one for one in (*self._ending, before) if one.goes()]
            before.end(why, until)
        if chosen.on:
            self.of[name] = made = self._made(name, chosen, secret)
            made.start(before)

    def keep(self, db: Any, name: str) -> None:
        """What a request chose is kept, and the log goes so. The old target still gets what was there by then: only the
        server where it was chosen knows when that was, so its watch must not see the change first."""
        with self._alone:
            db.commit()
            self._configure(name, CHANGED)

    def look(self) -> None:
        """Each log as it is chosen now, here or on another server."""
        for name in LOGS:
            try:
                with self._alone:
                    self._configure(name, SEEN)
            except Exception as error:  # noqa: BLE001 - an aid: the next look tries again
                if not self.database.away.tells(error):
                    log.exception("the %s log could not be sent on", name)

    def _loop(self) -> None:
        while not self._stopped.wait(WATCH_EVERY):
            self.look()

    def start(self) -> None:
        self.look()
        self._watch.start()

    def stop(self) -> None:
        self._stopped.set()
        with self._alone:
            going, self.of = list(self.of.values()), {}
        for one in going:
            one.end(STOPPED)
        for one in (*self._ending, *going):
            one.join()


def test_and_save(db: Any, box: Any, name: str, values: dict[str, str], *, actor: Any, ip: str | None,
                  send: Callable[..., Any] | None = None) -> None:
    """One line sent with what is typed, and that kept when it went; Invalid and ChannelFailed say why not. Nothing of the
    database is held while it goes."""
    chosen = save(db, box, name, values, actor=actor, ip=ip, check=True)
    said = i18n.translate(TEST_LINE)
    if chosen.kind in MACHINES:
        secret = kept_secret(db, box, name)
        db.rollback()
        fields = {"level": "INFO", "logger": "flowyard"} if name == "app" else {"log": name}  # as its lines have
        outcome = targets.post(chosen, secret, [targets.document(utcnow(), **fields, message=said)], send=send)
        if outcome.error:
            raise channels.ChannelFailed(*outcome.error)
    else:
        deliver = channels.prepared(db, box, chosen.kind, i18n.translate(TEST_TITLE), said, to=chosen.addresses)
        db.rollback()
        deliver()
    save(db, box, name, values, actor=actor, ip=ip, check=True)
