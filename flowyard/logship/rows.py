# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two logs that are kept in the database, the API's and the audit, sent on from there (plan 85). How far each came is
kept beside them (models.LogFeed), so nothing is lost while the target or Flowyard is down, and of several servers one
sends at a time.

It goes by the numbers of the rows, not by their time: a request is written once it ends, with the time it began. On
PostgreSQL a transaction may write a lower number after a higher one was read; the numbers passed over are kept and
looked for again, as are the rows the target had no time for."""
from __future__ import annotations

import itertools
import json
import secrets
import socket
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from .. import api_log, audit_log, i18n, instance_settings
from ..db import added, clock
from ..models import ApiRequest, AuditEvent, LogFeed
from . import targets
from .feed import CHANGED, Batch, Feed, line_of, log
from .setting import load
from .targets import Outcome

LEASE = timedelta(minutes=10)  # a server that goes away while it sends holds the others no longer
AN_ADDRESS = timedelta(minutes=2)  # and more for each address an e-mail goes to
HOST = socket.gethostname()[:50]
PROCESS = f"{HOST}:{secrets.token_hex(4)}"  # this server, since it started
MOST_LEFT = 2000  # numbers looked for again: all those set aside (feed.MOST_ASIDE), and of those nobody saw the newest
Said = tuple[datetime, str, dict[str, Any]]  # when a row happened, what it says to a person, and its own fields for a machine

_feeds = itertools.count()


def _request(one: api_log.RequestRow) -> Said:
    """A request with an API key, by the time it began."""
    said = (f"{one.method} {one.path} {one.status}, {one.key_name}{f' ({one.owner_name})' if one.owner_name else ''}, "
            f"{one.client_ip or '—'}, {one.duration_ms} ms")
    return one.at, said, {"id": one.id, "key": one.key_name, "key_id": one.key_id, "owner": one.owner_name, "method": one.method,
                          "path": one.path, "status": one.status, "client_ip": one.client_ip, "duration_ms": one.duration_ms}


def _event(one: audit_log.Event) -> Said:
    """An event of the audit. Its details are text: each kind of event has other ones, and an index takes a field in one
    form only."""
    row, target = one.row, one.target
    about = f"{i18n.translate(target.kind)} {target.name}" if target.kind else ""
    said = " – ".join(part for part in (audit_log.words_of(row.action), about, " · ".join(audit_log.details_of(one.details)), row.ip)
                      if part)
    who = f"{one.who} ({one.email})" if one.email else one.who
    return row.at, f"{who}: {said}", {
        "id": row.id, "action": row.action, "actor": one.who, "actor_id": row.actor_id, "actor_email": one.email or row.actor_email,
        "target_type": row.target_type, "target_id": row.target_id, "target": target.name or None,
        "details": json.dumps(one.recorded, ensure_ascii=False), "client_ip": row.ip}


# (its table, what reads rows of it, what each of them says)
KEPT: dict[str, tuple[Any, Callable[[Session, Sequence[int]], list[Any]], Callable[[Any], Said]]] = {
    "api": (ApiRequest, api_log.by_number, _request), "audit": (AuditEvent, audit_log.by_number, _event)}


class Kept(Feed):
    """The API log or the audit on its way. Turned off or sent elsewhere, the old target gets what was there by then once
    more: the audit's last word is who turned it off."""

    goes_at = CHANGED

    def __init__(self, name: str, *given: Any, **more: Any) -> None:
        super().__init__(name, *given, **more)
        self.table, self.read, self.say = KEPT[name]
        self.here = f"{PROCESS}:{next(_feeds)}"  # who holds the lease
        self.until: int | None = None  # the last row it sends, once it ended
        self._begun = False

    # -- its life ---------------------------------------------------------------------------------
    def start(self, before: Feed | None = None) -> None:
        try:
            self._begin()
        except Exception:  # noqa: BLE001 - a busy database: at the first look then
            log.warning("the %s log is sent on a little later: its place could not be read", self.name, exc_info=True)
        super().start(before)

    def _begin(self) -> None:
        """Its place in the log: where it came to last, now where it is new."""
        with self.database.session() as db:
            if db.get(LogFeed, self.name) is None:
                added(db, LogFeed(name=self.name, since=clock(db), after_id=self.newest(db)))
            # a lease of this machine from before it started is of a server that is gone
            ours = LogFeed.lease_by.startswith(f"{HOST}:", autoescape=True), ~LogFeed.lease_by.startswith(f"{PROCESS}:", autoescape=True)
            db.execute(update(LogFeed).where(LogFeed.name == self.name, *ours).values(lease_until=None, lease_by=None))
        self._begun = True

    def newest(self, db: Session) -> int:
        return db.scalar(select(func.max(self.table.id))) or 0

    def end(self, why: str, until: int | None = None) -> None:
        self.until = until
        super().end(why, until)

    # -- what waits -------------------------------------------------------------------------------
    def _numbers(self, db: Session, feed: LogFeed, most: int) -> list[int]:
        """The numbers of the rows that wait, the oldest first, without those set aside. Two questions, each of a few rows of
        the index: as one, PostgreSQL read the whole index for a hundred numbers that never come."""
        ids = select(self.table.id).order_by(self.table.id)
        if self.until is not None:
            ids = ids.where(self.table.id <= self.until)
        left = [number for number in feed.left if number not in self.aside]
        found = list(db.scalars(ids.where(self.table.id.in_(left)).limit(most))) if left else []
        return found + list(db.scalars(ids.where(self.table.id > feed.after_id).limit(most - len(found))))

    def _its_time(self, db: Session, feed: LogFeed) -> bool:
        return not self.people or clock(db) >= (feed.sent_at or feed.since) + timedelta(minutes=self.chosen.every)

    def take(self, last: bool) -> Batch | None:
        if not self._begun:
            self._begin()
        with self.database.session() as db:  # where nothing waits, nothing is written
            feed = db.get(LogFeed, self.name)
            if feed is None or not last and (load(db, self.name) != self.chosen or not self._its_time(db, feed)) \
                    or not self._numbers(db, feed, 1):
                return None  # another choice: this feed ends in a moment (Feeds)
        return self._leased(lambda db, feed: self._message(db, feed, last) if self.people else
                            self._data(db, feed, self._numbers(db, feed, self.size)), last)

    def take_one(self, number: int) -> Batch | None:
        return self._leased(lambda db, feed: self._data(db, feed, [number]))

    def _leased(self, made: Callable[[Session, LogFeed], Batch | None], last: bool = False) -> Batch | None:
        """What `made` reads while this feed holds the lease, which it gives back when nothing is there; None too when another
        server sends. The lease is taken by itself: on SQLite nobody else writes while a transaction does."""
        with self.database.session() as db:
            now = clock(db)
            lease = LEASE + AN_ADDRESS * len(self.chosen.addresses.split(","))
            free = or_(LogFeed.lease_until.is_(None), LogFeed.lease_until < now, LogFeed.lease_by == self.here)
            if not db.execute(update(LogFeed).where(LogFeed.name == self.name, free).values(lease_until=now + lease, lease_by=self.here)
                              .execution_options(synchronize_session=False)).rowcount:
                return None
        batch = None
        try:
            with self.database.session() as db:
                feed = db.get(LogFeed, self.name)
                if feed is not None and (last or load(db, self.name) == self.chosen):
                    batch = made(db, feed)
            return batch
        finally:
            if batch is None:
                self._write()

    def _data(self, db: Session, feed: LogFeed, numbers: list[int]) -> Batch | None:
        mask, documents = self.mask(), []
        with i18n.language(i18n.FALLBACK_LANGUAGE):  # machines read English
            for at, said, own in map(self.say, self.read(db, numbers)):
                own = {name: mask(value) if isinstance(value, str) else value for name, value in own.items()}
                documents.append(targets.document(at, log=self.name, message=mask(said), **own))
        if not documents:  # the rows went meanwhile
            return None
        there = [one["id"] for one in documents]
        return Batch(len(there), lambda: targets.post(self.chosen, self.secret, documents, once=True, send=self.send), there,
                     documents[0]["message"], self._place(feed, there[-1], set(there)))

    def _message(self, db: Session, feed: LogFeed, last: bool) -> Batch | None:
        if not last and not self._its_time(db, feed):  # another server has just sent it
            return None
        ids = select(self.table.id)
        left = list(db.scalars(ids.where(self.table.id.in_(feed.left)))) if feed.left else []
        after = self.table.id > feed.after_id
        upto = self.newest(db) if self.until is None else self.until
        new = db.scalar(select(func.count()).where(after, self.table.id <= upto)) or 0
        if not left and not new:
            return None
        # before the lines are read: one written in between goes twice rather than never
        seen = {*left, *db.scalars(ids.where(after, self.table.id <= upto, self.table.id > upto - MOST_LEFT))}
        newest = db.scalars(ids.where(after, self.table.id <= upto).order_by(self.table.id.desc()).limit(targets.MOST_LINES)).all()
        numbers = [*newest, *left][:targets.MOST_LINES]
        zone, mask = instance_settings.time_zone(db), self.mask()
        with i18n.language(instance_settings.instance_language(db)):
            lines = [line_of(at, zone, mask(said)) for at, said, _own in map(self.say, self.read(db, numbers))]
        count = len(left) + new
        return Batch(count, self.message(db, lines, count), place=self._place(feed, upto, seen))

    @staticmethod
    def _place(feed: LogFeed, highest: int, seen: set[int]) -> tuple[int, list[int]]:
        """Where the feed stands once the rows up to `highest` went, and the numbers among them nobody saw yet."""
        passed = range(max(feed.after_id + 1, highest - MOST_LEFT), highest)
        return max(feed.after_id, highest), [number for number in (*feed.left, *passed) if number not in seen]

    # -- how it ended -----------------------------------------------------------------------------
    def note(self, batch: Batch, outcome: Outcome) -> None:
        values: dict[str, Any] = {"error": list(outcome.error) if outcome.error else None}
        again = [batch.numbers[at] for at in outcome.again] if batch.numbers else []
        if outcome.went or outcome.refused or self.aside.keys() & set(again):
            after_id, left = batch.place
            waiting = {*self.aside, *again}  # of numbers nobody saw only the newest are kept, of these every one
            values |= {"after_id": after_id, "refused": LogFeed.refused + outcome.refused,
                       "left": sorted({*left, *again}, key=lambda number: (number in waiting, number))[-MOST_LEFT:]}
        self._write(values, went=outcome.went > 0)

    def _write(self, values: dict[str, Any] | None = None, *, went: bool = False) -> None:
        """The lease given back, and what is new of the feed; nothing when the lease is not this feed's any more."""
        def write(db: Session) -> None:
            db.execute(update(LogFeed).where(LogFeed.name == self.name, LogFeed.lease_by == self.here)
                       .values(lease_until=None, lease_by=None, **(values or {}), **({"sent_at": clock(db)} if went else {}))
                       .execution_options(synchronize_session=False))

        self.database.insist(write)

    def status(self, db: Session) -> dict[str, Any]:
        feed = db.get(LogFeed, self.name)
        if feed is None:
            return {"sent_at": None, "waiting": 0, "left_out": 0, "error": None}
        waiting = db.scalar(select(func.count()).where(self.table.id > feed.after_id)) or 0
        if feed.left:
            waiting += db.scalar(select(func.count()).where(self.table.id.in_(feed.left))) or 0
        return {"sent_at": feed.sent_at, "waiting": waiting, "left_out": feed.refused, "error": feed.error}
