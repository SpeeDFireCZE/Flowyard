# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks of the starts Telegram message and Discord message (plan 36; spec 2026-12-04 chat starts and
variables, A), as runs/mailboxes.py looks at mailboxes.

- The wanted steps (production while on; UAT while on and Run in UAT too) are grouped by their place: a Telegram bot
  by its token's hash (Telegram gives each update to one reader only, so a bot is read once and each message handed
  to every step that uses it, each by its own filters), a Discord channel by its credential and channel.
- A place due is claimed as a schedule's slot (UPDATE ... WHERE next_look_at = the time it saw), then read outside a
  transaction: Telegram by getUpdates (long polling), Discord by the channel's messages after the last one.
- The first look of a place only remembers where the newest message is: no flood of old ones.
- Each message's runs are queued and the cursor moved on in one transaction (UPDATE ... WHERE cursor = the one
  read): two servers never run a message twice, a crash leaves it unrun only with its cursor.
- A look that fails runs nothing and says why in the log once, until it fails otherwise or works again; a token
  never in what it says."""
from __future__ import annotations

import concurrent.futures
import hashlib
import logging
import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import authors, instance_settings, maintenance, nodes
from ..credentials import runtime
from ..db import savepoint
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import ChatPlace, User, Workflow, utcnow
from ..net import client as http
from ..nodes.base import uat_too
from ..nodes.services import chat
from ..nodes import only_when
from .start import QueueFull, WorkflowGone, queue_run, switched_on

log = logging.getLogger("flowyard.runs")

KINDS = {"telegramTrigger": "telegram", "discordTrigger": "discord"}
DISCORD_API = "https://discord.com"  # the tests point it at a server of their own
LONG_POLL_SECONDS = 25  # Telegram holds the question until a message comes, at most this
TELEGRAM_EVERY = timedelta(seconds=1)
ONLY_MESSAGES = "%5B%22message%22%2C%22channel_post%22%5D"  # allowed_updates=["message","channel_post"], quoted
POLL_SECONDS = 1
PARALLEL = 4  # places read at once
MAX_MESSAGES = 50  # a look's messages at most (oldest first; the rest next time)
REFUSED = N_("{service} refused the look: {detail}")
NO_MESSAGE_YET = N_("No message yet: send one to the bot.")
UNREADABLE = "Its credential cannot be read now."  # the log's words (English, as the log)
NOT_ITS_HOST = N_("The credential goes only to {service}.")


class _Taken(Exception):
    """Another server moved the cursor first: it runs these messages."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _person(db: Session, watcher: dict[str, Any]) -> Any:
    """Whom a watcher reads its credential for: its version's author (authors.py), or who looks by hand."""
    return authors.of_kept(db, watcher["workflow"], watcher.get("number"), watcher.get("saved_by"))


def _watchers(db: Session) -> list[dict[str, Any]]:
    """Every chat start that is on: its workflow, environment, step, version and credential."""
    found = []
    for workflow, environment, version in switched_on(db):
        for node in version.definition.get("nodes", []):
            credential = (node.get("credentials") or {}).get("bot") \
                if node.get("type") in KINDS and uat_too(node, environment) else None
            if credential:
                found.append({"workflow": workflow.id, "environment": environment, "node": node,
                              "kind": KINDS[node["type"]], "credential": credential,
                              "params": nodes.REGISTRY[node["type"]].merged_params(node.get("params")),
                              "definition": version.definition, "number": version.number,
                              "saved_by": version.saved_by})
    return found


def _place(db: Session, box: Any, watcher: dict[str, Any]) -> str | None:
    """Where a step reads: a bot's token's hash, or a credential and channel; None when its credential cannot be
    read (the look of its place says nothing for it)."""
    if watcher["kind"] == "discord":
        return f"{watcher['credential']}:{str(watcher['params'].get('channel') or '').strip()}"
    try:
        values = runtime.values_for(db, box, _person(db, watcher), watcher["environment"],
                                    watcher["credential"], watcher["workflow"], for_run=True)
    except Exception:  # noqa: BLE001 - a credential gone or no longer usable: the step reads nothing
        return None
    return _hash(str(values.get("token") or ""))


def _sync(db: Session, box: Any, now: datetime) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """The places as the steps want them (a new one looks now; one no longer wanted gone); its watchers."""
    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    unread: list[dict[str, Any]] = []
    for watcher in _watchers(db):
        place = _place(db, box, watcher)
        if place is None:
            unread.append(watcher)
        else:
            wanted.setdefault((watcher["kind"], place), []).append(watcher)
    rows = list(db.scalars(select(ChatPlace)))
    # A credential that cannot be read now (a vault down, access gone) keeps its place and cursor: the messages
    # sent meanwhile run when it can be read again; said once (review of plans 34-36, I3).
    kept = {row.id: watcher for watcher in unread for row in rows
            if row.kind == watcher["kind"] and row.credential_id == watcher["credential"]}
    for row in rows:
        if (row.kind, row.place) not in wanted and row.id not in kept:
            db.execute(delete(ChatPlace).where(ChatPlace.id == row.id))
        elif row.id in kept and row.last_problem != UNREADABLE:
            row.last_problem = UNREADABLE
            log.warning("the %s start of workflow %s cannot read its messages: %s", row.kind,
                        kept[row.id]["workflow"], UNREADABLE)
    for kind, place in wanted.keys() - {(row.kind, row.place) for row in rows}:
        try:  # another server may make it at the same time: then it is there (review of plans 34-36, minor)
            with savepoint(db):
                db.add(ChatPlace(kind=kind, place=place, next_look_at=now,
                                 credential_id=wanted[(kind, place)][0]["credential"]))
                db.flush()
        except IntegrityError:
            pass
    db.flush()
    return wanted


def _every(kind: str, watchers: list[dict[str, Any]]) -> timedelta:
    if kind == "telegram":  # held while its long poll lasts; the look frees it (review of plans 34-36, I4)
        return timedelta(seconds=LONG_POLL_SECONDS + 15)
    seconds = [one["params"].get("every") for one in watchers]
    return timedelta(seconds=min((max(5, min(300, int(value))) for value in seconds
                                  if isinstance(value, (int, float)) and not isinstance(value, bool)), default=10))


def _claim(db: Session, box: Any, now: datetime, busy: frozenset[int] = frozenset()) -> list[dict[str, Any]]:
    if maintenance.on():  # the database moves (plan 48): nothing is looked at
        return []
    wanted = _sync(db, box, now)
    claimed = []
    due = db.execute(select(ChatPlace.id, ChatPlace.kind, ChatPlace.place, ChatPlace.next_look_at, ChatPlace.cursor)
                     .where(ChatPlace.next_look_at <= now).order_by(ChatPlace.next_look_at)).all()
    for place_id, kind, place, seen, cursor in due:
        watchers = wanted.get((kind, place))
        if not watchers or place_id in busy:
            continue
        held = now + _every(kind, watchers)
        taken = db.execute(update(ChatPlace).where(ChatPlace.id == place_id, ChatPlace.next_look_at == seen)
                           .values(next_look_at=held, last_look_at=now)
                           .execution_options(synchronize_session=False)).rowcount
        if taken:  # else another server looks
            claimed.append({"place": place_id, "kind": kind, "cursor": cursor, "watchers": watchers, "at": now,
                            "held": held})
    return claimed


def _no_file(*_args: Any) -> Any:
    raise StepFailed(REFUSED, service="chat", detail="a file instead of an answer")


def _ask(url: str, values: Any, allowed: list[str], service: str, headers: list[tuple[str, str]],
         secrets: list[str]) -> Any:
    """GET `url` of the service with the credential's values; the answer's JSON; StepFailed in words without secrets."""
    if (urlsplit(url).hostname or "").lower() not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_HOST, service=service)
    try:
        answer = http.send("GET", url, params=[], headers=headers, timeout=LONG_POLL_SECONDS + 15, allowed=allowed,
                           form="json", to_file=_no_file, secret_headers=("Authorization",))
    except http.RequestFailed as failed:
        raise StepFailed(REFUSED, service=service, detail=runtime.mask(f"{failed.kind}", secrets)) from None
    body = answer.body
    if answer.status >= 400 or (isinstance(body, dict) and body.get("ok") is False):
        detail = (body.get("description") or body.get("message")) if isinstance(body, dict) else None
        raise StepFailed(REFUSED, service=service, detail=runtime.mask(str(detail or f"HTTP {answer.status}"),
                                                                        secrets)[:200])
    return body


def _telegram_item(update: dict[str, Any]) -> dict[str, Any]:
    message = update.get("message") or update.get("channel_post") or {}
    text = str(message.get("text") or message.get("caption") or "")
    sender = message.get("from") or {}
    room = message.get("chat") or {}
    first = text.split()[0] if text.startswith("/") and text.split() else None
    return {"text": text, "chat": {"id": room.get("id"), "type": room.get("type"), "title": room.get("title")
                                   or " ".join(filter(None, [room.get("first_name"), room.get("last_name")]))},
            "from": {"id": sender.get("id"), "name": " ".join(filter(None, [sender.get("first_name"),
                                                                             sender.get("last_name")])),
                     "username": sender.get("username")},
            "message_id": message.get("message_id"),
            "date": datetime.fromtimestamp(message["date"], UTC).isoformat() if message.get("date") else None,
            "command": first.split("@", 1)[0] if first else None, "telegram": update}


def _telegram(values: Any, allowed: list[str], cursor: str | None, secrets: list[str],
              _params: dict[str, Any]) -> list[tuple[str, Any]]:
    """(the cursor after it, its item) of each new update; the first look: [(where the newest is, None)]."""
    token = str(values.get("token") or "")
    base = f"{chat.TELEGRAM_API}/bot{token}/getUpdates"
    if cursor is None:
        found = _ask(f"{base}?offset=-1&timeout=0", values, allowed, "Telegram", [], secrets).get("result") or []
        return [(str(found[-1]["update_id"] + 1) if found else "0", None)]
    # only messages (review of plans 34-36, I5); an update without one moves the cursor with no run
    found = _ask(f"{base}?offset={int(cursor)}&timeout={LONG_POLL_SECONDS}&limit={MAX_MESSAGES}"
                 f"&allowed_updates={ONLY_MESSAGES}", values, allowed, "Telegram", [], secrets).get("result") or []
    return [(str(one["update_id"] + 1), _telegram_item(one) if one.get("message") or one.get("channel_post") else None)
            for one in found if isinstance(one.get("update_id"), int)]


_bots: dict[str, str] = {}  # a Discord bot's token's hash -> its own user id (its own messages never run)


def _bot_id(values: Any, allowed: list[str], secrets: list[str]) -> str:
    token = str(values.get("token") or "")
    key = _hash(token)
    if key not in _bots:
        me = _ask(f"{DISCORD_API}/api/v10/users/@me", values, allowed, "Discord", [("Authorization", f"Bot {token}")],
                  secrets)
        _bots[key] = str((me or {}).get("id") or "")
    return _bots[key]


def _discord_item(found: dict[str, Any]) -> dict[str, Any]:
    author = found.get("author") or {}
    return {"text": str(found.get("content") or ""), "channel_id": str(found.get("channel_id") or ""),
            "author": {"id": str(author.get("id") or ""), "name": author.get("global_name") or author.get("username"),
                       "bot": bool(author.get("bot"))},
            "message_id": str(found.get("id") or ""), "date": found.get("timestamp"), "discord": found}


def _discord(values: Any, allowed: list[str], cursor: str | None, secrets: list[str],
             params: dict[str, Any]) -> list[tuple[str, Any]]:
    """(the message's id, its item) of each new message, oldest first; the bot's own move the cursor with no run;
    the first look: [(the newest message's id, None)]."""
    token = str(values.get("token") or "")
    channel = str(params.get("channel") or "").strip()
    headers = [("Authorization", f"Bot {token}")]
    base = f"{DISCORD_API}/api/v10/channels/{channel}/messages"
    if cursor is None:
        found = _ask(f"{base}?limit=1", values, allowed, "Discord", headers, secrets) or []
        return [(str(found[0]["id"]) if found else "0", None)]
    found = _ask(f"{base}?after={int(cursor)}&limit={MAX_MESSAGES}", values, allowed, "Discord", headers, secrets) or []
    own = _bot_id(values, allowed, secrets)
    return [(str(one["id"]), None if str((one.get("author") or {}).get("id")) == own else _discord_item(one))
            for one in sorted(found, key=lambda one: int(one["id"]))]


READERS = {"telegram": _telegram, "discord": _discord}


def _passes(watcher: dict[str, Any], item: dict[str, Any]) -> bool:
    """Whether a step takes this message, by its own filters."""
    params = watcher["params"]
    if not only_when.fits(params, only_when.chat_values(watcher["kind"], item)):  # plan 76
        return False
    if watcher["kind"] == "telegram":
        chats = {one.strip() for one in str(params.get("chats") or "").split(",") if one.strip()}
        if chats and str((item.get("chat") or {}).get("id")) not in chats:
            return False
        return not (params.get("commands_only") in (True, "true") and not item.get("command"))
    author = item.get("author") or {}
    return not author.get("bot") or params.get("bots_too") in (True, "true")


def _run(database: Any, look: dict[str, Any], before: str | None, after: str, item: dict[str, Any] | None) -> list[int]:
    """The runs of one message (every step that takes it) and the cursor moved on, in one transaction."""
    queued = []
    with database.session() as db:
        moved = db.execute(update(ChatPlace).where(ChatPlace.id == look["place"], ChatPlace.cursor == before
                                                   if before is not None else ChatPlace.cursor.is_(None))
                           .values(cursor=after, **({"last_item": item} if item is not None else {}))
                           .execution_options(synchronize_session=False)).rowcount
        if not moved:
            raise _Taken()
        for watcher in look["watchers"] if item is not None else []:
            if not _passes(watcher, item):
                continue
            try:
                execution = queue_run(db, db.get(Workflow, watcher["workflow"]), environment=watcher["environment"],
                                      start_node=watcher["node"], definition=watcher["definition"],
                                      version_number=watcher["number"], items=[{"json": item}], while_on=True)
            except (QueueFull, WorkflowGone):
                log.warning("a chat message of workflow %s was left out: its queue is full or it is off",
                            watcher["workflow"])
                continue
            queued.append(execution.id)
    return queued


def _said(database: Any, look: dict[str, Any], text: str | None) -> None:
    kept = text[:255] if text else None
    with database.session() as db:
        if db.scalar(select(ChatPlace.last_problem).where(ChatPlace.id == look["place"])) == kept:
            return
        db.execute(update(ChatPlace).where(ChatPlace.id == look["place"]).values(last_problem=kept)
                   .execution_options(synchronize_session=False))
    if text:
        log.warning("the %s start of workflow %s cannot read its messages: %s", look["kind"],
                    look["watchers"][0]["workflow"], text)
    else:
        log.info("the %s start of workflow %s reads its messages again", look["kind"], look["watchers"][0]["workflow"])


def _look(database: Any, box: Any, look: dict[str, Any]) -> list[int]:
    """One place: its new messages' runs; a failure said once."""
    secrets: list[str] = []
    queued: list[int] = []
    problem = None
    watcher = look["watchers"][0]
    try:
        with database.session() as db:
            values = runtime.values_for(db, box, _person(db, watcher), watcher["environment"],
                                        watcher["credential"], watcher["workflow"], for_run=True)
            allowed = instance_settings.http_allowed_hosts(db)
        secrets = runtime.secrets_of(values)
        cursor = look["cursor"]
        for after, item in READERS[look["kind"]](values, allowed, cursor, secrets, watcher["params"]):
            queued += _run(database, look, cursor, after, item)
            cursor = after
    except _Taken:
        pass
    except StepFailed as failed:
        try:
            problem = runtime.mask(failed.message.format(**failed.values), secrets)
        except (KeyError, IndexError, ValueError):
            problem = failed.message
    except Exception as error:  # noqa: BLE001 - said by its kind only: its words can carry a message's content
        problem = f"An unexpected {type(error).__name__}."
    _said(database, look, problem)
    if look["kind"] == "telegram":  # its long poll ended: the next look may come in a second
        with database.session() as db:
            db.execute(update(ChatPlace).where(ChatPlace.id == look["place"], ChatPlace.next_look_at == look["held"])
                       .values(next_look_at=look["at"] + TELEGRAM_EVERY).execution_options(synchronize_session=False))
    return queued


def newest(db: Session, box: Any, actor: User, workflow_id: int, node: dict[str, Any]) -> dict[str, Any]:
    """A run by hand (as Email received's): the newest message of the step's place that its filters take;
    StepFailed NO_MESSAGE_YET without one (the editor says so)."""
    watcher = {"workflow": workflow_id, "environment": "uat", "node": node, "kind": KINDS[node["type"]],
               "credential": (node.get("credentials") or {}).get("bot"),
               "params": nodes.REGISTRY[node["type"]].merged_params(node.get("params")), "saved_by": actor.id}
    if watcher["credential"] and watcher["kind"] == "discord":  # only a credential the person may use (review I2)
        runtime.values_for(db, box, actor, "uat", watcher["credential"], workflow_id)
    place = _place(db, box, watcher) if watcher["credential"] else None
    item = db.scalar(select(ChatPlace.last_item).where(ChatPlace.kind == watcher["kind"], ChatPlace.place == place)) \
        if place is not None else None
    if not isinstance(item, dict) or not _passes(watcher, item):
        raise StepFailed(NO_MESSAGE_YET)
    return item


def look(database: Any, files: Any, box: Any, now: datetime) -> list[int]:
    """One pass, waiting for each place (the tests): the places due, read; the ids of the runs queued."""
    with database.session() as db:
        claimed = _claim(db, box, now)
    if not claimed:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        results = list(pool.map(lambda one: _look(database, box, one), claimed))
    return [run for found in results for run in found]


class ChatPoller:
    """The thread of the server that claims the places every POLL_SECONDS and reads them in a pool of its own (a
    Telegram bot's long poll never holds the others); each look wakes the workers for its own runs."""

    def __init__(self, database: Any, files: Any, box: Any, wake: Any = None, poll: float = POLL_SECONDS) -> None:
        self.database, self.box, self.wake, self.poll = database, box, wake, poll
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="flowyard-chats", daemon=True)
        # each look on a daemon thread of its own, PARALLEL at once: a long poll never holds the server's exit (review)
        self.slots = threading.BoundedSemaphore(PARALLEL)
        self.busy: set[int] = set()
        self.lock = threading.Lock()

    def _loop(self) -> None:
        while not self.stopped.wait(self.poll):
            try:
                with self.lock:
                    busy = frozenset(self.busy)
                with self.database.session() as db:
                    claimed = _claim(db, self.box, utcnow(), busy)
                for one in claimed:
                    with self.lock:
                        self.busy.add(one["place"])
                    threading.Thread(target=self._one, args=(one,), name="flowyard-chat", daemon=True).start()
            except Exception as error:  # noqa: BLE001 - the next pass tries again
                log.warning("a look at the chats failed: %s", type(error).__name__)

    def _one(self, one: dict[str, Any]) -> None:
        try:
            with self.slots:
                if not self.stopped.is_set() and _look(self.database, self.box, one) and self.wake is not None:
                    self.wake()
        finally:
            with self.lock:
                self.busy.discard(one["place"])

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(10)
