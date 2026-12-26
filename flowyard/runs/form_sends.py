# SPDX-License-Identifier: AGPL-3.0-or-later
"""A form's send (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): its values checked field by field, and the
send kept under a random id that only the browser that sent it opens (approach A: the browser goes at once to a
page that waits for the run). The upkeep forgets sends after KEEP."""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from .. import form_conditions
from ..i18n_keys import N_
from ..models import FormSend, utcnow

KEEP = timedelta(hours=24)
FILL_IN = N_("Fill this in.")
NOT_AN_EMAIL = N_("An email address such as ada@example.com.")
NOT_A_NUMBER = N_("A number such as 1500 or 12.5, without a comma between the thousands.")
NOT_A_DATE = N_("A date.")
NOT_AN_OPTION = N_("Choose one of the options.")
TICK = N_("Tick this.")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MAX_EMAIL = 254  # characters an address has at most; the pattern's time grows by their square
# digits, by threes with spaces between them if you like, and decimals after a point or a comma
NUMBER = re.compile(r"[+-]?(?:\d+|\d{1,3}(?:[ \u00a0\u202f]\d{3})+)?(?:[.,]\d*)?")
UNSURE = re.compile(r"[+-]?[1-9]\d{0,2},\d{3}")  # 10,000: ten thousand to some, ten to others


def _number(text: str) -> int | float | None:
    if NUMBER.fullmatch(text) is None or UNSURE.fullmatch(text):
        return None
    plain = re.sub(r"\s", "", text).replace(",", ".")
    try:
        found = float(plain) if "." in plain else int(plain)
    except ValueError:  # no digit at all, or more of them than Python reads
        return None
    return found if isinstance(found, int) or math.isfinite(found) else None


def _date(text: str) -> str | None:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _email(text: str) -> str | None:
    return text if len(text) <= MAX_EMAIL and EMAIL.fullmatch(text) else None


# What reads the text of a field of the kind (None: it is none), and what is said then; any other text is as it is
READERS = {"email": (_email, NOT_AN_EMAIL), "number": (_number, NOT_A_NUMBER), "date": (_date, NOT_A_DATE)}


def values_of(fields: list[dict[str, Any]], form: dict[str, Any], files: dict[str, Any]) \
        -> tuple[dict[str, Any], dict[str, str]]:
    """(the item's json, the problems by field name) of what was sent: a number as a number, a checkbox as
    true/false, a date as YYYY-MM-DD, an empty field left out; `files`: the names of the file fields sent."""
    values: dict[str, Any] = {}
    problems: dict[str, str] = {}
    seen: dict[str, str] = {}  # what each shown field had, for the conditions of those after it (plan 44)
    for field in fields:
        name, kind = field["name"], field["kind"]
        if kind == "page":
            continue
        shown_if = field.get("show_if")
        if isinstance(shown_if, dict) and not form_conditions.shown(shown_if, seen.get(shown_if.get("field"), "")):
            seen[name] = ""  # hidden: empty for the conditions after it, as on the page (review of the night, I5)
            continue  # neither required nor taken
        raw = form.get(name)
        given = str((raw[-1] if isinstance(raw, list) else raw) or "")
        text = given if kind == "long_text" else given.strip()
        if kind == "checkbox":
            seen[name] = "on" if given else ""
            values[name] = bool(text)
            if field["required"] and not text:
                problems[name] = TICK
            continue
        seen[name] = given.strip()
        if kind == "file":
            if field["required"] and name not in files:
                problems[name] = FILL_IN
            continue
        if not text.strip():
            if field["required"]:
                problems[name] = FILL_IN
            continue
        if kind == "choice":
            found, wrong = text if text in field["options"] else None, NOT_AN_OPTION
        else:
            read, wrong = READERS.get(kind, (str, None))
            found = read(text)
        if found is None:
            problems[name] = wrong
        else:
            values[name] = found
    return values, problems


def _browser(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def id_of(page: Any, browser_secret: str, data: dict[str, Any], files: list[tuple[str, str, int]]) -> str:
    """The send's id, the address of its waiting page. The same page sent again by the same browser with the same
    answers and files (field, name, size) has the same one: a double click, or a reload when the answer got lost, is one
    send. A page without an id of its own (`page`): a new id each time."""
    if not isinstance(page, str) or not page:
        return secrets.token_urlsafe(32)
    told = json.dumps([page, browser_secret, data, files], sort_keys=True)
    return hashlib.sha256(told.encode()).hexdigest()


def make(db: Session, send_id: str, browser_secret: str, found: dict[str, Any], execution_id: int) -> None:
    """Keep the send of the form `found` for the browser whose secret this is."""
    db.add(FormSend(id=send_id, workflow_id=found["workflow_id"], environment=found["environment"],
                    path=found["path"], execution_id=execution_id, browser=_browser(browser_secret)))


def find(db: Session, send_id: str, browser_secret: str | None) -> FormSend | None:
    """The send, for the browser that sent it while it is kept; None for another browser or an old send."""
    if not send_id or len(send_id) > 64 or not browser_secret:
        return None
    send = db.get(FormSend, send_id)
    if send is None or not secrets.compare_digest(send.browser, _browser(browser_secret)) \
            or send.created_at <= utcnow() - KEEP:
        return None
    return send


def forget_old(db: Session, now: datetime) -> int:
    """The upkeep: sends older than KEEP go."""
    return db.execute(delete(FormSend).where(FormSend.created_at <= now - KEEP)).rowcount or 0
