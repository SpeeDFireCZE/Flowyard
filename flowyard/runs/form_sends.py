# SPDX-License-Identifier: AGPL-3.0-or-later
"""A form's send (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): its values checked field by field, and the
send kept under a random id that only the browser that sent it opens (approach A: the browser goes at once to a
page that waits for the run). The upkeep forgets sends after KEEP."""
from __future__ import annotations

import hashlib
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
NOT_AN_EMAIL = N_("An e-mail address such as ada@example.com.")
NOT_A_NUMBER = N_("A number.")
NOT_A_DATE = N_("A date.")
NOT_AN_OPTION = N_("Choose one of the options.")
TICK = N_("Tick this.")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MAX_VALUE = 20_000  # characters of one field


def _number(text: str) -> int | float | None:
    try:
        found = float(text.replace(",", ".")) if not text.lstrip("+-").isdigit() else int(text)
    except ValueError:
        return None
    return found if not isinstance(found, float) or math.isfinite(found) else None


def _date(text: str) -> str | None:
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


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
        given = raw[-1] if isinstance(raw, list) else raw
        if kind == "checkbox":
            seen[name] = "on" if given else ""
        else:
            seen[name] = str(given or "").strip()
        text = (given or "").strip() if kind != "long_text" else str(given or "")
        text = text[:MAX_VALUE]
        if kind == "checkbox":
            values[name] = bool(text)
            if field["required"] and not text:
                problems[name] = TICK
            continue
        if kind == "file":
            if field["required"] and name not in files:
                problems[name] = FILL_IN
            continue
        if not text.strip():
            if field["required"]:
                problems[name] = FILL_IN
            continue
        if kind == "email" and not EMAIL.fullmatch(text):
            problems[name] = NOT_AN_EMAIL
        elif kind == "number":
            number = _number(text)
            if number is None:
                problems[name] = NOT_A_NUMBER
            else:
                values[name] = number
            continue
        elif kind == "date":
            found = _date(text)
            if found is None:
                problems[name] = NOT_A_DATE
            else:
                values[name] = found
            continue
        elif kind == "choice" and text not in field["options"]:
            problems[name] = NOT_AN_OPTION
        values[name] = text
    return values, problems


def _browser(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def make(db: Session, *, workflow_id: int, node_id: str, environment: str, path: str, execution_id: int,
         browser_secret: str) -> str:
    """Keep the send for the browser whose secret this is; its id (the address of its waiting page)."""
    send_id = secrets.token_urlsafe(32)
    db.add(FormSend(id=send_id, workflow_id=workflow_id, node_id=node_id, environment=environment, path=path,
                    execution_id=execution_id, browser=_browser(browser_secret)))
    db.flush()
    return send_id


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
