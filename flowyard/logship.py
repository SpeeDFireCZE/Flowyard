# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log sent on (plan 42; the owner, 3. and 4. 12.: OpenSearch, Elasticsearch, Logstash; spec 2026-12-05 log
shipping).

- Settings → Log → Send the log on: on or off, where (an http(s) address), the form (`bulk`: OpenSearch and
  Elasticsearch's _bulk, one index; `json`: a JSON array of the lines, as Logstash's http input with the json codec
  takes it), how it signs in (none, user and password, an API key: kept encrypted), the lowest level sent.
- Each line the log file gets (the root logger, Flowyard's at INFO) goes into a queue of at most MAX_QUEUE lines; a
  thread sends them in batches of at most BATCH every few seconds. A line that finds the queue full is left out and
  counted; a batch that fails is tried again after a pause, at most RETRIES times, then left out and counted.
- What goes out is masked as the log page masks it (applog.mask): the known secrets, read anew every few minutes,
  and whatever looks like one. The address is the admin's: an internal host is allowed (it is the admin's choice).
- The thread's own lines and the HTTP clients' never go into the queue (no loop)."""
from __future__ import annotations

import base64
import dataclasses
import io
import json
import logging
import queue
import re
import socket
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from . import __version__, applog, audit, instance_settings
from .i18n_keys import N_

log = logging.getLogger("flowyard.logship")

KEY = "log.shipping"
SECRET_KEY = "log.shipping.secret"
KINDS = {"bulk": N_("OpenSearch or Elasticsearch (_bulk)"), "json": N_("Logstash (http input, JSON)")}
AUTHS = {"none": N_("None#signing in"), "basic": N_("User and password"), "apikey": N_("API key")}
LEVELS = ("INFO", "WARNING", "ERROR")
INDEX = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
MAX_QUEUE = 10_000
BATCH = 500
EVERY = 2.0  # seconds between batches
RETRIES = 3
SECRETS_EVERY = 300.0  # seconds between readings of the known secrets
TIMEOUT = 10.0
SKIPPED = ("flowyard.logship", "httpx", "httpcore")

BAD_URL = N_("Enter an address that starts with http:// or https://.")
BAD_INDEX = N_("An index has small letters, digits, dots, - and _, at most 100 characters.")
NO_USER = N_("Enter the user.")
NO_SECRET = N_("Enter it: nothing is kept yet.")


@dataclasses.dataclass(frozen=True)
class Shipping:
    on: bool = False
    url: str = ""
    kind: str = "bulk"
    index: str = "flowyard"
    auth: str = "none"
    user: str = ""
    level: str = "INFO"


class Invalid(Exception):
    def __init__(self, problems: dict[str, str]) -> None:
        super().__init__(", ".join(problems))
        self.problems = problems


def load(db: Any) -> Shipping:
    try:
        stored = json.loads(instance_settings.get(db, KEY) or "{}")
        return Shipping(**{field.name: stored[field.name] for field in dataclasses.fields(Shipping)
                           if field.name in stored})
    except (ValueError, TypeError):
        return Shipping()


def save(db: Any, box: Any, values: dict[str, str], *, actor: Any, ip: str | None) -> Shipping:
    """Settings → Log: Invalid with each field's problem; an empty secret keeps the one kept."""
    problems: dict[str, str] = {}
    url = values.get("url", "").strip()
    parts = urlsplit(url)
    on = values.get("on") == "1"
    if (url or on) and (parts.scheme not in ("http", "https") or not parts.hostname or len(url) > 500):
        problems["url"] = BAD_URL
    kind = values.get("kind") if values.get("kind") in KINDS else "bulk"
    index = values.get("index", "").strip() or "flowyard"
    if kind == "bulk" and not INDEX.fullmatch(index):
        problems["index"] = BAD_INDEX
    auth = values.get("auth") if values.get("auth") in AUTHS else "none"
    user = values.get("user", "").strip()[:200]
    if auth == "basic" and not user:
        problems["user"] = NO_USER
    secret = values.get("secret", "")
    if auth != "none" and not secret:  # nothing typed: the kept one is used
        before = load(db)
        if not instance_settings.get_secret(db, SECRET_KEY, box):
            problems["secret"] = NO_SECRET
        elif (url, auth) != (before.url, before.auth):
            # the kept one is for the address and the way it was entered for (security audit of 12. 12.)
            problems["secret"] = instance_settings.SECRET_AGAIN
    if problems:
        raise Invalid(problems)
    chosen = Shipping(on=on, url=url, kind=kind, index=index, auth=auth, user=user,
                      level=values.get("level") if values.get("level") in LEVELS else "INFO")
    instance_settings.set(db, KEY, json.dumps(dataclasses.asdict(chosen)))
    if secret:
        instance_settings.set_secret(db, SECRET_KEY, secret, box)
    if actor is not None:  # never the secret
        audit.record(db, "log.shipping_changed", actor=actor, ip=ip,
                     details={**dataclasses.asdict(chosen), "new_sign_in_value": bool(secret)})
    return chosen


def document(record: logging.LogRecord, host: str) -> dict[str, Any]:
    """A line as it goes out (before masking)."""
    message = record.getMessage()
    if record.exc_info and record.exc_info[0] is not None:
        message += "\n" + logging.Formatter().formatException(record.exc_info)
    return {"@timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname, "logger": record.name, "message": message, "host": host,
            "service": "flowyard", "version": __version__}


def body(chosen: Shipping, documents: list[dict[str, Any]]) -> tuple[str, bytes, str]:
    """(address, body, content type) of one batch."""
    if chosen.kind == "bulk":
        action = json.dumps({"index": {"_index": chosen.index}})
        lines = "".join(f"{action}\n{json.dumps(one, ensure_ascii=False)}\n" for one in documents)
        return chosen.url.rstrip("/") + "/_bulk", lines.encode(), "application/x-ndjson"
    return chosen.url, json.dumps(documents, ensure_ascii=False).encode(), "application/json"


def headers(chosen: Shipping, secret: str | None) -> list[tuple[str, str]]:
    if chosen.auth == "basic":
        pair = base64.b64encode(f"{chosen.user}:{secret or ''}".encode()).decode()
        return [("Authorization", f"Basic {pair}")]
    if chosen.auth == "apikey":
        return [("Authorization", f"ApiKey {secret or ''}")]
    return []


class Handler(logging.Handler):
    """Puts each line into the shipper's queue; never blocks, never raises."""

    def __init__(self, shipper: Shipper) -> None:
        super().__init__(logging.INFO)
        self.shipper = shipper

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(SKIPPED) or record.levelno < self.shipper.level:
            return
        try:
            self.shipper.lines.put_nowait(document(record, self.shipper.host))
        except Exception:  # noqa: BLE001 - the queue is full, or a line cannot be made: left out
            self.shipper.dropped += 1


class Shipper:
    """The queue and the thread that sends it (one an instance; started and set again by configure)."""

    def __init__(self, database: Any, settings: Any, box: Any, *, send: Callable[..., Any] | None = None) -> None:
        self.database, self.settings, self.box = database, settings, box
        self.lines: queue.Queue[dict[str, Any]] = queue.Queue(MAX_QUEUE)
        self.chosen, self.secret, self.level = Shipping(), None, logging.INFO
        self.host = socket.gethostname()
        self.dropped = self.sent = 0
        self.last_sent_at: datetime | None = None
        self.last_error = ""
        self._send = send
        self._secrets: list[str] = []
        self._secrets_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.handler = Handler(self)

    # -- set up -----------------------------------------------------------------------------------
    def configure(self) -> None:
        """Read the setting again; attach or detach the handler; start the thread when on."""
        with self.database.session() as db:
            self.chosen = load(db)
            self.secret = instance_settings.get_secret(db, SECRET_KEY, self.box) if self.chosen.auth != "none" \
                else None
        self.level = getattr(logging, self.chosen.level, logging.INFO)
        root = logging.getLogger()
        if self.chosen.on and self.chosen.url:
            if self.handler not in root.handlers:
                root.addHandler(self.handler)
            if self._thread is None or not self._thread.is_alive() or self._stop.is_set():
                self._stop = threading.Event()  # its own: one still ending after Off never takes it (each thread
                self._thread = threading.Thread(target=self._loop, args=(self._stop,), name="flowyard-logship",
                                                daemon=True)  # waits on the event it was started with)
                self._thread.start()
        else:  # off: nothing more goes, what waits included; the thread ends (review of the night, minor)
            root.removeHandler(self.handler)
            self._stop.set()
            while True:
                try:
                    self.lines.get_nowait()
                except queue.Empty:
                    break

    def stop(self) -> None:
        logging.getLogger().removeHandler(self.handler)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=TIMEOUT + 2)
            self._thread = None

    # -- sending ----------------------------------------------------------------------------------
    def _known_secrets(self) -> list[str]:
        if time.monotonic() - self._secrets_at > SECRETS_EVERY:
            try:
                with self.database.session() as db:
                    self._secrets = applog.known_secrets(db, self.settings, self.box)
            except Exception:  # noqa: BLE001 - the patterns still mask; the database may be down
                self._secrets = applog.known_secrets(None, self.settings, None)
            self._secrets_at = time.monotonic()
        return self._secrets

    def take(self) -> list[dict[str, Any]]:
        batch = []
        while len(batch) < BATCH:
            try:
                batch.append(self.lines.get_nowait())
            except queue.Empty:
                break
        return batch

    def ship(self, batch: list[dict[str, Any]]) -> bool:
        """One batch, masked; whether it went (the failure kept in last_error)."""
        from .net import client as http

        secrets = self._known_secrets()
        masked = [{**one, "message": applog.mask(one["message"], secrets)} for one in batch]
        address, content, kind = body(self.chosen, masked)
        sent_headers = [("Content-Type", kind), *headers(self.chosen, self.secret)]
        host = urlsplit(address).hostname or ""

        def no_file(*_args: Any) -> Any:
            raise http.RequestFailed("file")

        try:
            answer = (self._send or http.send)(
                "POST", address, params=[], headers=sent_headers, content=io.BytesIO(content), timeout=TIMEOUT,
                allowed=[host], form="text", to_file=no_file, secret_headers=("Authorization",))
        except http.RequestFailed as failed:
            self.last_error = applog.mask(str(failed.kind), secrets)[:300]
            return False
        if answer.status >= 300 or (self.chosen.kind == "bulk" and '"errors":true' in str(answer.body or "")):
            self.last_error = f"HTTP {answer.status}"
            return False
        self.sent += len(batch)
        self.last_sent_at, self.last_error = datetime.now(UTC), ""
        return True

    def _loop(self, stop: threading.Event) -> None:
        while not stop.wait(EVERY):
            self.flush()
        self.flush(tries=1)  # what waits at the stop, once

    def flush(self, tries: int = RETRIES) -> None:
        while True:
            batch = self.take()
            if not batch:
                return
            for attempt in range(tries):
                if self.ship(batch):
                    break
                if attempt + 1 < tries and self._stop.wait(min(30.0, 2.0 * (attempt + 1))):
                    tries = attempt + 2  # stopping: one more try at most
            else:
                self.dropped += len(batch)
                log.warning("the log could not be sent on: %s (%s lines left out)", self.last_error, len(batch))
                return

    def status(self) -> dict[str, Any]:
        return {"sent": self.sent, "dropped": self.dropped, "waiting": self.lines.qsize(),
                "last_sent_at": self.last_sent_at, "last_error": self.last_error}
