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
  read): two servers never run a message twice, a crash leaves it unrun only with its cursor. It goes to the steps
  that watch the place as it comes, by the versions they have then: Telegram may hold a look for 25 seconds.
- Every step reads by the right of its own version's author, also when others read the same place.
- A look that took all it may is followed by another at once. One that fails runs nothing and says why in the log
  once, until it fails otherwise or works again; a token never in what it says."""
from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .. import authors, instance_settings, maintenance, nodes
from ..credentials import runtime
from ..db import added
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import ChatPlace, User
from ..net import client as http
from ..nodes.base import uat_too
from ..nodes.services import chat
from ..nodes import only_when
from ..whole_numbers import is_number
from .pollers import Poller
from .start import QueueFull, WorkflowGone, queue_start, starts_on

log = logging.getLogger("flowyard.runs")

KINDS = {"telegramTrigger": "telegram", "discordTrigger": "discord"}
DISCORD_API = "https://discord.com"  # the tests point it at a server of their own
LONG_POLL_SECONDS = 25  # Telegram holds the question until a message comes, at most this
TELEGRAM_EVERY = timedelta(seconds=1)
FAILED_EVERY = timedelta(seconds=5)
REFUSED_EVERY = timedelta(seconds=30)  # a bot Telegram refuses (its token revoked) is asked less often
ONLY_MESSAGES = "%5B%22message%22%2C%22channel_post%22%5D"  # allowed_updates=["message","channel_post"], quoted
POLL_SECONDS = 1
MAX_MESSAGES = 50  # a look's messages at most (oldest first; the rest next time)
REFUSED = N_("{service} refused the look: {detail}")
NO_MESSAGE_YET = N_("No message yet: send one to the bot.")
NOBODY_ASKS = N_("Switch the workflow on and send the bot a message: Flowyard asks for its messages only then.")
UNREADABLE = "Its credential cannot be read now."  # the log's words (English, as the log)
NOT_ITS_HOST = N_("The credential goes only to {service}.")


class _Taken(Exception):
    """Another server moved the cursor first, or the database began to move: these messages run there."""


class _Refused(StepFailed):
    """The service has no such bot, or lets it in no more."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _watchers(db: Session) -> list[dict[str, Any]]:
    """Every chat start that is on: its workflow, environment, step, version and credential."""
    return [_watcher(one.node, one.workflow_id, one.environment, start=one) for one in starts_on(db, *KINDS)
            if uat_too(one.node, one.environment) and (one.node.get("credentials") or {}).get("bot")]


def _watcher(node: dict[str, Any], workflow_id: int, environment: str, **more: Any) -> dict[str, Any]:
    return {"workflow": workflow_id, "environment": environment, "node": node, "kind": KINDS[node["type"]],
            "credential": (node.get("credentials") or {}).get("bot"),
            "params": nodes.REGISTRY[node["type"]].merged_params(node.get("params")), **more}


def _reader(db: Session, box: Any, watcher: dict[str, Any]) -> Any:
    """What reads the credential of a step that is on, for the author of its version."""
    person = authors.of_kept(db, watcher["workflow"], watcher["start"].number, None)
    return runtime.reader(db, box, person, watcher["environment"], watcher["credential"], watcher["workflow"], for_run=True)


def _step(watcher: dict[str, Any]) -> tuple[Any, ...]:
    return watcher["workflow"], watcher["environment"], watcher["node"].get("id"), watcher["credential"], \
        watcher["params"].get("channel")


def _places(db: Session, box: Any, watchers: list[dict[str, Any]],
            known: dict[tuple[Any, ...], str] | None = None) -> list[tuple[dict[str, Any], str | None]]:
    """Each step with where it reads (_place_of); None for one whose credential cannot be read for whom it acts: it gets
    nothing then. While its vault does not answer, the place `known` of the step. The transaction, in which nothing is
    written yet, ends before a vault is asked."""
    readers, found = [], []
    for watcher in watchers:
        try:
            readers.append(_reader(db, box, watcher))
        except Exception:  # noqa: BLE001 - a credential gone or no longer usable
            readers.append(None)
    db.commit()
    for watcher, read in zip(watchers, readers, strict=True):
        try:
            found.append((watcher, _place_of(watcher, read()) if read is not None else None))
        except Exception:  # noqa: BLE001 - a vault that fails, or a secret no longer there
            found.append((watcher, (known or {}).get(_step(watcher))))
    return found


def _place_of(watcher: dict[str, Any], values: Any) -> str:
    """A bot's token's hash, or a credential and channel."""
    if watcher["kind"] == "discord":
        return f"{watcher['credential']}:{str(watcher['params'].get('channel') or '').strip()}"
    return _hash(str(values.get("token") or ""))


def _watching(db: Session, box: Any, look: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps that watch the look's place now."""
    same = [one for one in _watchers(db) if one["kind"] == look["kind"]]
    known = {_step(one): look["at_place"] for one in look["watchers"]}
    return [one for one, place in _places(db, box, same, known) if place == look["at_place"]]


_unread: set[tuple[Any, ...]] = set()  # the steps said to be unable to read, each once until it can again


def _say_unread(watcher: dict[str, Any], readable: bool) -> None:
    step = _step(watcher)
    if readable:
        _unread.discard(step)
    elif step not in _unread:
        _unread.add(step)
        log.warning("the %s start of workflow %s cannot read its messages: %s", watcher["kind"], watcher["workflow"],
                    UNREADABLE)


def _sync(db: Session, box: Any, now: datetime) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """The places as the steps want them (a new one looks now; one no longer wanted gone); its watchers."""
    wanted: dict[tuple[str, str], list[dict[str, Any]]] = {}
    unread: list[dict[str, Any]] = []
    for watcher, place in _places(db, box, _watchers(db)):
        _say_unread(watcher, place is not None)
        if place is None:
            unread.append(watcher)
        else:
            wanted.setdefault((watcher["kind"], place), []).append(watcher)
    rows = list(db.scalars(select(ChatPlace)))
    # A credential that cannot be read now (a vault down, access gone) keeps its place and cursor: the messages
    # sent meanwhile run when it can be read again (review of plans 34-36, I3).
    kept = {(watcher["kind"], watcher["credential"]) for watcher in unread}
    for row in rows:
        watchers = wanted.get((row.kind, row.place))
        if watchers is None and (row.kind, row.credential_id) not in kept:
            db.execute(delete(ChatPlace).where(ChatPlace.id == row.id))
        elif watchers is None:
            row.last_problem = UNREADABLE
        elif row.credential_id not in {one["credential"] for one in watchers}:  # another one of the same bot
            row.credential_id = watchers[0]["credential"]
    for kind, place in wanted.keys() - {(row.kind, row.place) for row in rows}:  # or another server makes it now
        added(db, ChatPlace(kind=kind, place=place, next_look_at=now, credential_id=wanted[(kind, place)][0]["credential"]))
    db.flush()
    return wanted


def _every(kind: str, watchers: list[dict[str, Any]]) -> timedelta:
    if kind == "telegram":  # held while its long poll lasts; the look frees it (review of plans 34-36, I4)
        return timedelta(seconds=LONG_POLL_SECONDS + 15)
    seconds = [one["params"].get("every") for one in watchers]
    return timedelta(seconds=min((max(5, min(300, int(value))) for value in seconds if is_number(value)), default=10))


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
                           .values(next_look_at=held)
                           .execution_options(synchronize_session=False)).rowcount
        if taken:  # else another server looks
            claimed.append({"id": place_id, "kind": kind, "at_place": place, "cursor": cursor, "watchers": watchers,
                            "at": now, "held": held, "waits": kind == "telegram"})  # its question waits for a message
    return claimed


def _due_again(db: Session, look: dict[str, Any], at: datetime) -> None:
    """The next look at the place `at`, not once its claim runs out."""
    db.execute(update(ChatPlace).where(ChatPlace.id == look["id"], ChatPlace.next_look_at == look["held"])
               .values(next_look_at=at).execution_options(synchronize_session=False))


def _ask(url: str, values: Any, allowed: list[str], service: str, headers: list[tuple[str, str]],
         secrets: list[str]) -> Any:
    """GET `url` of the service with the credential's values; the answer's JSON; StepFailed in words without secrets."""
    if (urlsplit(url).hostname or "").lower() not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_HOST, service=service)
    try:
        answer = http.send("GET", url, params=[], headers=headers, timeout=LONG_POLL_SECONDS + 15, allowed=allowed,
                           form="json", secret_headers=("Authorization",))
    except http.RequestFailed as failed:
        raise StepFailed(REFUSED, service=service, detail=runtime.mask(f"{failed.kind}", secrets)) from None
    said = answer.fields
    if answer.status >= 400 or said.get("ok") is False:
        detail = said.get("description") or said.get("message") or f"HTTP {answer.status}"
        raise (_Refused if answer.status in (401, 403, 404) else StepFailed)(
            REFUSED, service=service, detail=runtime.mask(str(detail), secrets)[:200])
    return answer.body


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
        return bool(item.get("command")) or not params["commands_only"]
    return params["bots_too"] or not (item.get("author") or {}).get("bot")


def _run(database: Any, box: Any, look: dict[str, Any], before: str | None, after: str,
         item: dict[str, Any] | None) -> list[int]:
    """The runs of one message and the cursor moved on. A workflow saved just now has another version: once more with
    the steps as they are then."""
    try:
        return _run_once(database, box, look, before, after, item)
    except WorkflowGone:
        look.pop("watching", None)
        return _run_once(database, box, look, before, after, item, last=True)


def _run_once(database: Any, box: Any, look: dict[str, Any], before: str | None, after: str,
              item: dict[str, Any] | None, last: bool = False) -> list[int]:
    """The runs of every step that takes the message and the cursor moved on, in one transaction."""
    queued = []
    with database.session() as db:
        if maintenance.on():
            raise _Taken()
        if item is not None and "watching" not in look:  # before the write: a vault may be asked
            look["watching"] = _watching(db, box, look)
        moved = db.execute(update(ChatPlace).where(ChatPlace.id == look["id"], ChatPlace.cursor == before)
                           .values(cursor=after, **({"last_item": item} if item is not None else {}))
                           .execution_options(synchronize_session=False)).rowcount
        if not moved:
            raise _Taken()
        for watcher in look["watching"] if item is not None else []:
            if not _passes(watcher, item):
                continue
            try:
                queued.append(queue_start(db, watcher["start"], [{"json": item}]).id)
            except (QueueFull, WorkflowGone) as refused:
                if isinstance(refused, WorkflowGone) and not last:
                    raise
                log.warning("a chat message of workflow %s was left out: its queue is full or it is off",
                            watcher["workflow"])
    return queued


def _said(database: Any, look: dict[str, Any], text: str | None) -> None:
    kept = text[:255] if text else None
    with database.session() as db:
        if db.scalar(select(ChatPlace.last_problem).where(ChatPlace.id == look["id"])) == kept:
            return
        db.execute(update(ChatPlace).where(ChatPlace.id == look["id"]).values(last_problem=kept)
                   .execution_options(synchronize_session=False))
    if text:
        log.warning("the %s start of workflow %s cannot read its messages: %s", look["kind"],
                    look["watchers"][0]["workflow"], text)
    else:
        log.info("the %s start of workflow %s reads its messages again", look["kind"], look["watchers"][0]["workflow"])


def _look(database: Any, box: Any, look: dict[str, Any], stopping: Any) -> list[int]:
    """One place: its new messages' runs; a failure said once. What comes after the server's stop is left to the next
    one (the poller gives the place back)."""
    secrets: list[str] = []
    queued: list[int] = []
    problem, wait = None, TELEGRAM_EVERY if look["kind"] == "telegram" else None
    watcher = look["watchers"][0]
    try:
        with database.session() as db:
            read, allowed = _reader(db, box, watcher), instance_settings.http_allowed_hosts(db)
        values = read()
        secrets = runtime.secrets_of(values)
        cursor = look["cursor"]
        found = READERS[look["kind"]](values, allowed, cursor, secrets, watcher["params"])
        if stopping():
            return []
        for after, item in found:
            queued += _run(database, box, look, cursor, after, item)
            cursor = after
        if len(found) >= MAX_MESSAGES:  # there may be more
            wait = timedelta(0)
    except _Taken:
        pass
    except StepFailed as failed:
        problem = runtime.mask(failed.words(), secrets)
        wait = wait and (REFUSED_EVERY if isinstance(failed, _Refused) else FAILED_EVERY)
    except Exception as error:  # noqa: BLE001 - said by its kind only: its words can carry a message's content
        problem, wait = f"An unexpected {type(error).__name__}.", wait and FAILED_EVERY
    if stopping():
        return queued
    _said(database, look, problem)
    if wait is not None:
        with database.session() as db:
            _due_again(db, look, look["at"] + wait)
    return queued


def newest(db: Session, box: Any, actor: User, workflow_id: int, node: dict[str, Any]) -> dict[str, Any]:
    """A run by hand (as Email received's): the newest message of the step's place that its filters take;
    StepFailed NO_MESSAGE_YET without one (the editor says so)."""
    watcher = _watcher(node, workflow_id, "uat")
    if not watcher["credential"]:
        raise StepFailed(NO_MESSAGE_YET)
    # only a credential the person may use (review I2); one that cannot be read says so
    read = runtime.reader(db, box, actor, "uat", watcher["credential"], workflow_id)
    db.commit()  # nothing is written yet: a vault may be asked
    place = _place_of(watcher, read())
    found = db.execute(select(ChatPlace.last_item).where(ChatPlace.kind == watcher["kind"],
                                                         ChatPlace.place == place)).one_or_none()
    if found is None:
        raise StepFailed(NOBODY_ASKS)
    if not isinstance(found.last_item, dict) or not _passes(watcher, found.last_item):
        raise StepFailed(NO_MESSAGE_YET)
    return found.last_item


def poller(database: Any, box: Any, wake: Any = None) -> Poller:
    return Poller("chats", database, claim=lambda db, now, busy: _claim(db, box, now, busy), give_back=_due_again,
                  look=lambda look, stopping: _look(database, box, look, stopping), every=POLL_SECONDS, wake=wake)
