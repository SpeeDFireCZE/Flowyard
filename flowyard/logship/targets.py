# SPDX-License-Identifier: AGPL-3.0-or-later
"""One batch of a log sent to where it goes (plans 42 and 85).

Machines take each line as data: `bulk`, OpenSearch and Elasticsearch's _bulk into one index; `json`, a JSON array posted to
an address (any webhook, Logstash's http input). The address is the admin's: an internal host is allowed. People get a
message: an e-mail through the instance's mail server, or Telegram, Discord and ntfy as Settings → Notifications has them;
what does not fit into one is counted in it."""
from __future__ import annotations

import base64
import hashlib
import io
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .. import __version__, i18n, strict_json
from ..credentials.runtime import request_failed
from ..i18n_keys import N_, Nn_
from ..net import client as http
from ..notifications import channels
from .setting import Shipping

TIMEOUT = 10.0
REFUSE_THE_BODY = (400, 413, 422)  # answers of a target that will not take it, however often it comes
SCHEMES = {"basic": "Basic", "apikey": "ApiKey", "bearer": "Bearer"}
# How much of a message each takes, in bytes: Telegram counts 4096 characters, Discord 2000, ntfy 4096 bytes.
ROOM = {"email": 500_000, "telegram": 4000, "discord": 1900, "ntfy": 4000}
MOST_LINES = 2000  # of a log looked at for one message

ANSWERED = N_("{service} answered {status}.")
TOOK_A_PART = N_("{service} did not take some of the lines ({status}).")
OLDER = Nn_("{count} older one did not fit here: Settings → Log has it.")


@dataclass(frozen=True)
class Outcome:
    """How a batch ended: which of it are to be sent again (their places), how many the target never takes, and why."""
    count: int
    again: Sequence[int] = ()
    refused: int = 0
    error: tuple[str, dict[str, Any]] | None = None  # an English text key and its values, never a secret
    odd: Sequence[int] = ()  # those of `again` it failed with while it took others

    @property
    def went(self) -> int:
        return self.count - len(self.again) - self.refused


# --- to a machine -----------------------------------------------------------------------------------------------------

def document(at: datetime, **fields: Any) -> dict[str, Any]:
    """A line of a log as a machine gets it: when it was, what it says, and whose it is."""
    return {"@timestamp": at.isoformat(timespec="milliseconds"), **fields, "service": "flowyard", "version": __version__}


def body(chosen: Shipping, documents: list[dict[str, Any]], *, once: bool = False) -> tuple[str, bytes, str]:
    """(address, body, content type) of one batch. `once`: a line that is sent twice, because nobody knows whether it
    came, is one in the index."""
    if chosen.kind == "json":
        return chosen.url, json.dumps(documents, ensure_ascii=False).encode(), "application/json"
    lines = []
    for one in documents:
        line = json.dumps(one, ensure_ascii=False)
        known = {"_id": hashlib.sha256(line.encode()).hexdigest()} if once else {}
        lines += [json.dumps({"index": {"_index": chosen.index, **known}}), line]
    return chosen.url.rstrip("/") + "/_bulk", "".join(f"{line}\n" for line in lines).encode(), "application/x-ndjson"


def headers(chosen: Shipping, secret: str | None) -> list[tuple[str, str]]:
    if chosen.auth == "none":
        return []
    given = secret or ""
    if chosen.auth == "basic":
        given = base64.b64encode(f"{chosen.user}:{given}".encode()).decode()
    return [("Authorization", f"{SCHEMES[chosen.auth]} {given}")]


def _codes_of(answer: Any, count: int) -> list[int]:
    """What a _bulk said of each of its `count` lines (their HTTP codes), [] when all were taken; an answer that names
    errors but not which lines counts as the target being busy with all of them."""
    try:
        said = strict_json.loads(answer or "{}")
        if not said.get("errors"):
            return []
        codes = [int(next(iter(one.values()))["status"]) for one in said["items"]]
    except (ValueError, TypeError, KeyError, AttributeError, StopIteration):
        codes = []
    return codes if len(codes) == count else [503] * count


def post(chosen: Shipping, secret: str | None, documents: list[dict[str, Any]], *, once: bool = False,
         send: Callable[..., Any] | None = None) -> Outcome:
    """The documents to a machine. Only an answer about a line itself says that it will never be taken: an index that may not
    be written to for a while (403), or is not there (404), is mended, and the lines wait for that. No redirect is followed:
    301 to 303 make a GET without the lines of it, whose 200 read as if they had gone."""
    count = len(documents)
    address, content, content_type = body(chosen, documents, once=once)
    host = urlsplit(address).hostname or ""
    try:
        answer = (send or http.send)(
            "POST", address, params=[], headers=[("Content-Type", content_type), *headers(chosen, secret)],
            content=io.BytesIO(content), timeout=TIMEOUT, allowed=[host], form="text", follow=False)
    except http.RequestFailed as failed:
        said = request_failed(failed, [secret] if secret else []).said()
        return Outcome(count, range(count), error=(channels.NOT_REACHED, {"service": host, **said}))
    said = {"service": host, "status": f"HTTP {answer.status}"}
    if answer.status >= 300:
        never = count == 1 and answer.status in REFUSE_THE_BODY  # of several, fewer at once are tried first
        return Outcome(count, () if never else range(count), int(never), (ANSWERED, said))
    codes = _codes_of(answer.body, count) if chosen.kind == "bulk" else []
    bad = {at: code for at, code in enumerate(codes) if code >= 300}
    if not bad:
        return Outcome(count)
    again = [at for at, code in bad.items() if code not in REFUSE_THE_BODY]
    odd = [at for at in again if bad[at] >= 500] if len(bad) < count else []
    return Outcome(count, again, len(bad) - len(again), (TOOK_A_PART, {**said, "status": f"HTTP {min(bad.values())}"}), odd)


# --- to people --------------------------------------------------------------------------------------------------------

def _that_fit(lines: list[str], room: int) -> list[str]:
    """The newest lines there is room for, in their order; of a single one that is longer, its beginning."""
    found: list[str] = []
    for line in reversed(lines):
        size = len(line.encode()) + 1
        if size > room:
            if not found:
                found.append(line.encode()[:room - 4].decode("utf-8", "ignore") + "…")
            break
        found.append(line)
        room -= size
    return found[::-1]


def message_text(kind: str, lines: list[str], count: int, address: str) -> str:
    """The text of a message: the newest of the `count` lines that fit, how many do not, and where they are."""
    address = f"\n\n{address}" if address else ""
    shown = _that_fit(lines, ROOM[kind] - len(address.encode()) - 200)  # and the sentence of those left out
    older = i18n.translate_plural(OLDER, count - len(shown)) + "\n\n" if count > len(shown) else ""
    said = "\n".join(shown)
    if kind == "discord":  # it draws Markdown: the name of a workflow would be a link
        said = "```\n" + said.replace("```", "\'\'\'") + "\n```"
    return older + said + address


def not_sent(count: int, failed: channels.ChannelFailed) -> Outcome:
    """A message that failed. One that some of the addresses took does not go again: they would get it each time."""
    return Outcome(count, () if failed.some_took_it else range(count), error=(failed.key, failed.values))


def deliver(message: Callable[[], None], count: int) -> Outcome:
    """A message for people sent (channels.prepared)."""
    try:
        message()
    except channels.ChannelFailed as failed:
        return not_sent(count, failed)
    return Outcome(count)
