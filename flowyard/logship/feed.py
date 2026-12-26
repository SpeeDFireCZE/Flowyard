# SPDX-License-Identifier: AGPL-3.0-or-later
"""A log on its way to its target (plans 42 and 85): a thread that takes what waits and sends it. What is the same for all
three is Feed; the application log, whose lines wait in memory, is here too, those kept in the database are in rows.py."""
from __future__ import annotations

import contextlib
import itertools
import logging
import queue
import socket
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Any

from .. import applog, i18n, instance_settings, strict_json
from ..i18n_keys import Nn_
from ..models import utcnow
from ..notifications import channels
from ..secret_box import SecretBox
from . import targets
from .setting import MACHINES, Shipping
from .targets import Outcome

log = logging.getLogger("flowyard.logship")

MAX_QUEUE = 10_000  # lines of the application log that wait
BATCH = 500
LOOK_EVERY = 2.0  # seconds
MOST_PAUSE = 300.0  # seconds between two tries of a target that does not take anything
OWN_PAUSE = 30.0  # after a trouble of Flowyard's own: the database is away
SECRETS_EVERY = 300.0  # seconds between readings of the known secrets
SETTLES = 10.0  # seconds in which a secret that was just encrypted is stored too
PATIENCE = 5  # tries of a line alone, after which those behind it go first, each tried once
TRIES = 3  # of a line alone while the target takes others, after which it is left out
MOST_ASIDE = 500
SKIPPED = ("flowyard.logship", "httpx", "httpcore")
# Why a feed ends: the server does, an admin chose anew, or this server sees that one did on another
STOPPED, CHANGED, SEEN = "stopped", "changed", "seen"

NEW = {"app": Nn_("Flowyard: {count} new line of the log"), "api": Nn_("Flowyard: {count} new request with an API key"),
       "audit": Nn_("Flowyard: {count} new event of the audit log")}


@dataclass(frozen=True)
class Batch:
    """Lines taken to be sent at once, or a message about them."""
    count: int
    send: Callable[[], Outcome]
    numbers: Sequence[int] = ()  # of the lines in their log; none of a message, which goes or waits as a whole
    first: str = ""  # what the first line says
    place: tuple[int, list[int]] = (0, [])  # rows.py: where the feed stands once they went


class Feed:
    """One log with one choice of where it goes, from its start to its end; another choice is another feed (Feeds).

    What does not go waits. It is tried again half as many at once, then after a pause that grows: a target that is slow, or
    takes no more than so much, gets through too. A line that fails alone again and again lets those behind it go first; one
    that fails while the target takes others is left out, counted and named in the application log. So a target that is away
    loses nothing, and one line it cannot take holds no other. For people a message goes at most once in the time chosen."""

    goes_at = ""  # STOPPED or CHANGED: the end before which what waits goes once more

    def __init__(self, name: str, database: Any, settings: Any, box: Any, chosen: Shipping, secret: str | None, *,
                 send: Callable[..., Any] | None = None) -> None:
        self.name, self.database, self.settings, self.box = name, database, settings, box
        self.chosen, self.secret, self.send = chosen, secret, send
        self.people = chosen.kind not in MACHINES
        self.size, self.pause = BATCH, 0.0
        self.failing = False
        self.aside: dict[int, int] = {}  # number of a line set aside: how often it failed while others went
        self._alone = 0  # how often lines failed alone since something went
        self._secrets: list[str] = []
        self._secrets_at: float | None = None
        self._before: Feed | None = None
        self._ended = threading.Event()
        self._once_more = False
        self._thread = threading.Thread(target=self._loop, name="flowyard-logship", daemon=True)

    # -- its life ---------------------------------------------------------------------------------
    def start(self, before: Feed | None = None) -> None:
        """`before`: the one it takes over from, whose end it waits for."""
        self._before = before
        self._thread.start()

    def newest(self, _db: Any) -> int | None:
        """The last line there is, where the lines have numbers of their own (rows.py)."""
        return None

    def end(self, why: str, until: int | None = None) -> None:
        """It sends nothing any more; before that once more what waits, where `why` is what it goes_at."""
        self._once_more = why == self.goes_at
        self._ended.set()

    def goes(self) -> bool:
        return self._thread.is_alive()

    def join(self) -> None:
        if self.goes():
            self._thread.join(targets.TIMEOUT + 2)

    def take_over(self, before: Feed) -> None:
        """What waits with the feed that ended."""

    def _loop(self) -> None:
        if self._before is not None:
            self._before.join()
            self.take_over(self._before)
            self._before = None
        while not self._ended.wait(self.pause or LOOK_EVERY):
            self.look()
        if self._once_more:
            self.look(last=True)

    # -- what a log does its own way --------------------------------------------------------------
    def take(self, last: bool) -> Batch | None:
        """What goes next, without the lines set aside; None when nothing waits, or its time has not come (`last`: it goes
        anyway)."""
        raise NotImplementedError

    def take_one(self, number: int) -> Batch | None:
        """That line alone; None when it is not there any more."""
        raise NotImplementedError

    def note(self, batch: Batch, outcome: Outcome) -> None:
        """How it ended: what went or never will is not taken again."""
        raise NotImplementedError

    # -- sending ----------------------------------------------------------------------------------
    def look(self, last: bool = False) -> None:
        """All that waits, a batch after another, until one does not go."""
        try:
            while self._goes_on(last) and (last or not self._ended.is_set()):
                pass
        except Exception as error:  # noqa: BLE001 - what waits is tried again
            self.pause = min(OWN_PAUSE, 2 * self.pause or LOOK_EVERY)
            if not self.database.away.tells(error):
                log.exception("the %s log could not be sent on", self.name)

    def _goes_on(self, last: bool) -> bool:
        """One batch sent; whether the next may go at once."""
        batch = self.take(last)
        if batch is None and self.aside:  # nothing else waits
            batch = self.take_one(next(iter(self.aside)))
        if batch is None:
            self.pause = 0.0
            return False
        outcome = batch.send()
        moved = self._set_aside(batch, outcome)
        self.note(batch, outcome)
        if outcome.went:
            self._works()
            if self.aside and not last:
                self._try_again()
        elif outcome.again:
            self._fails(batch, outcome, moved)
        if outcome.again:
            self.size = max(1, min(self.size, batch.count) // 2)
            return False
        self.size = min(BATCH, 2 * self.size)
        return True

    def _works(self) -> None:
        self.pause, self._alone = 0.0, 0
        if self.failing:
            self.failing = False
            log.info("the %s log is sent on again", self.name)

    def _fails(self, batch: Batch, outcome: Outcome, moved: bool) -> None:
        """Nothing of the batch went. Fewer of its lines, or the one after a line set aside, are tried soon; else it is tried
        later and later."""
        self.pause = 0.0 if moved or len(batch.numbers) > 1 else min(MOST_PAUSE, 2 * self.pause or LOOK_EVERY)
        if not self.failing:  # said once, until it works again
            self.failing = True
            log.warning("the %s log is not sent on, it waits: %s", self.name, _said(outcome))

    def _set_aside(self, batch: Batch, outcome: Outcome) -> bool:
        """Lines that hold the others are set aside: those a target that takes others fails with, and those that fail alone
        while nothing goes. Whether it is the line or the target is seen once others go (_try_again). True when there is
        another line to try now."""
        for at, number in enumerate(batch.numbers):
            if at not in outcome.again:
                self.aside.pop(number, None)
            elif number in self.aside:  # nothing else waits: another one of them the next time
                self.aside[number] = self.aside.pop(number)
                return False
        odd = [batch.numbers[at] for at in outcome.odd]
        if outcome.again and len(batch.numbers) == 1:
            self._alone += 1
            odd = batch.numbers if self._alone >= PATIENCE else []
        odd = odd[:MOST_ASIDE - len(self.aside)]
        self.aside.update(dict.fromkeys(odd, 0))
        return bool(odd)

    def _try_again(self) -> None:
        """One of those set aside, alone, now that the target has just taken others."""
        number, failed = next(iter(self.aside.items()))
        del self.aside[number]
        batch = self.take_one(number)
        if batch is None:
            return
        outcome = batch.send()
        if outcome.again and failed + 1 < TRIES:
            self.aside[number] = failed + 1
        elif outcome.again:
            outcome = Outcome(1, refused=1, error=outcome.error)
            log.warning("a line of the %s log is left out, its target takes the others but not this one (%s): %.200s", self.name,
                        _said(outcome), batch.first)
        self.note(batch, outcome)

    # -- what goes out ----------------------------------------------------------------------------
    def mask(self) -> Callable[[str], str]:
        """What hides the secrets as the log's page does: the known ones, read anew every few minutes and when one was
        stored, and whatever looks like one."""
        now, at = time.monotonic(), self._secrets_at
        if at is None or now - at > SECRETS_EVERY or at < SecretBox.encrypted_at + SETTLES:
            try:
                with self.database.session() as db:
                    self._secrets = applog.known_secrets(db, self.settings, self.box)
            except Exception:  # noqa: BLE001 - the patterns still mask; the database may be down
                self._secrets = applog.known_secrets(None, self.settings, None)
            self._secrets_at = now
        return applog.masker(self._secrets)

    def message(self, db: Any, lines: list[str], count: int) -> Callable[[], Outcome]:
        """What sends the message for people about the `count` lines, the last of which are `lines`."""
        page = f"{self.settings.public_origin}/settings?section=log&log_kind={self.name}" if self.settings.public_origin else ""
        try:
            with i18n.language(instance_settings.instance_language(db)):
                send = channels.prepared(db, self.box, self.chosen.kind, i18n.translate_plural(NEW[self.name], count),
                                         targets.message_text(self.chosen.kind, lines, count, page), to=self.chosen.addresses)
        except channels.ChannelFailed as failed:  # nothing is set there any more
            outcome = targets.not_sent(count, failed)
            return lambda: outcome
        return lambda: targets.deliver(send, count)


def _said(outcome: Outcome) -> str:
    key, values = outcome.error or ("", {})
    return i18n.translate_with(key, "en", **values)


def line_of(at: datetime, zone: tzinfo, said: str) -> str:
    """A line for people. One that goes on over more lines is indented there: none of them reads as another line."""
    return f"{at.astimezone(zone):%Y-%m-%d %H:%M:%S} " + "\n    ".join(said.splitlines())


# --- the application log ----------------------------------------------------------------------------------------------

def _document(record: logging.LogRecord, host: str) -> dict[str, Any]:
    """A line of the application log as it goes out (before masking)."""
    message = record.getMessage()
    if record.exc_info and record.exc_info[0] is not None:
        message += "\n" + logging.Formatter().formatException(record.exc_info)
    return targets.document(datetime.fromtimestamp(record.created, UTC), level=record.levelname, logger=record.name,
                            message=strict_json.whole(message), host=host)


class Handler(logging.Handler):
    """Puts each line into the feed's queue; never blocks, never raises."""

    def __init__(self, feed: Application) -> None:
        super().__init__(getattr(logging, feed.chosen.level))
        self.feed = feed

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(SKIPPED):  # what sending itself says: it would never end
            return
        try:
            self.feed.lines.put_nowait(_document(record, self.feed.host))
        except Exception:  # noqa: BLE001 - the queue is full, or a line cannot be made: left out
            self.feed.left_out += 1


class Application(Feed):
    """The application log: each line the log file gets waits in memory, at most MAX_QUEUE of them; one that finds no room is
    left out and counted. A message for people needs the newest ones only, and counts the others. Another target takes over
    what waits; turned off, nothing more goes; as the server stops, what waits goes once more."""

    goes_at = STOPPED

    def __init__(self, *given: Any, **more: Any) -> None:
        super().__init__(*given, **more)
        self.host = socket.gethostname()
        self.lines: queue.Queue[dict[str, Any]] = queue.Queue(MAX_QUEUE)
        self.held: dict[int, dict[str, Any]] = {}  # taken from the queue and not sent yet, by their numbers
        self.older = 0  # for people: how many more there are, not held any more
        self.left_out = 0
        self.last_sent_at: datetime | None = None
        self.error: tuple[str, dict[str, Any]] | None = None
        self._numbers: Iterator[int] = itertools.count()
        self._message_at = time.monotonic()
        self.handler = Handler(self)

    def start(self, before: Feed | None = None) -> None:
        for logger in applog.written_loggers():
            logger.addHandler(self.handler)
        super().start(before)

    def end(self, why: str, until: int | None = None) -> None:
        for logger in applog.written_loggers():
            logger.removeHandler(self.handler)
        super().end(why, until)

    def take_over(self, before: Feed) -> None:
        assert isinstance(before, Application)
        before._hold(len(before.held) + before.lines.qsize())
        self.held, self._numbers, self.older, self._message_at = before.held, before._numbers, before.older, before._message_at
        self.left_out += before.left_out

    def _hold(self, most: int) -> None:
        """Lines from the queue, until `most` of them are held."""
        with contextlib.suppress(queue.Empty):
            while len(self.held) < most:
                self.held[next(self._numbers)] = self.lines.get_nowait()

    def take(self, last: bool) -> Batch | None:
        if self.people:
            return self._message(last)
        self._hold(self.size + len(self.aside))
        numbers = [number for number in self.held if number not in self.aside][:self.size]
        return self._data(numbers) if numbers else None

    def take_one(self, number: int) -> Batch | None:
        return self._data([number]) if number in self.held else None

    def _data(self, numbers: list[int]) -> Batch:
        mask = self.mask()
        documents = [{**self.held[number], "message": mask(self.held[number]["message"])} for number in numbers]
        return Batch(len(numbers), lambda: targets.post(self.chosen, self.secret, documents, send=self.send), numbers,
                     documents[0]["message"])

    def _message(self, last: bool) -> Batch | None:
        self._hold(len(self.held) + self.lines.qsize())
        while len(self.held) > targets.MOST_LINES:
            del self.held[next(iter(self.held))]
            self.older += 1
        if not self.held or not last and time.monotonic() - self._message_at < self.chosen.every * 60:
            return None
        mask, count = self.mask(), self.older + len(self.held)
        with self.database.session() as db:
            zone = instance_settings.time_zone(db)
            lines = [line_of(datetime.fromisoformat(one["@timestamp"]), zone, f"{one['level']} {one['logger']}: {mask(one['message'])}")
                     for one in self.held.values()]
            return Batch(count, self.message(db, lines, count))

    def note(self, batch: Batch, outcome: Outcome) -> None:
        if self.people and not outcome.again:
            self.held, self.older = {}, 0
        for at, number in enumerate(batch.numbers):
            if at not in outcome.again:
                del self.held[number]
        self.left_out += outcome.refused
        self.error = outcome.error
        if outcome.went:
            self.last_sent_at, self._message_at = utcnow(), time.monotonic()

    def status(self, _db: Any) -> dict[str, Any]:
        return {"sent_at": self.last_sent_at, "waiting": self.lines.qsize() + len(self.held) + self.older, "left_out": self.left_out,
                "error": self.error}
