# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit log as the admins read it (plan 84; Settings → Log → Audit log): what people did, the newest first, a page at a
time. The events are written by flowyard.audit; what each is called is in audit_words.

Who and what an event is about are named as they are called now, as long as they are there; else as the event says. The
admins of the instance see every project anyway, so nothing here is new to them."""
from __future__ import annotations

import dataclasses
import json
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import date, timedelta, tzinfo
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from . import audit_words, i18n, projects, strict_json
from .api_log import PAGE_SIZE, Page, shown_page
from .i18n_keys import N_
from .insights import midnight
from .models import ApiKey, AuditEvent, Credential, Execution, Group, OidcProvider, Project, SecretStore, User, Workflow
from .roles import require_admin
from .text_keys import fold
from .whole_numbers import whole

MAX_DETAIL = 300  # characters of one on the page; the download has it whole
LOG_FORBIDDEN = N_("Only the admins of the instance read the audit log.")
YES, NO = N_("yes#a value"), N_("no#a value")
# What an event may be about that is named as it is called now (a custom step never gets another name: the event has it); a
# run before the workflow it is of, a credential before its project
TABLES = {"execution": Execution, "credential": Credential, "workflow": Workflow, "project": Project, "user": User, "group": Group,
          "api_key": ApiKey, "secret_store": SecretStore, "oidc_provider": OidcProvider}
# The details that hold the number of a row, which says nothing to a person
NUMBERS = {"member_id", "principal_id", "project_id", "owner_id", "provider_id", "source_id", "user_id", "jira_id", "user", "group"}


@dataclasses.dataclass(frozen=True)
class Filters:
    who: str = ""  # a part of a name or an e-mail
    area: str = ""  # of audit_words.AREAS
    ip: str = ""  # the start of the address
    since: date | None = None  # days of the instance's time zone, both included
    until: date | None = None


@dataclasses.dataclass(frozen=True)
class Target:
    kind: str  # a text key of audit_words.TARGETS, "" for none
    name: str
    href: str | None = None


@dataclasses.dataclass(frozen=True)
class Event:
    row: AuditEvent
    who: str  # the name now, the e-mail kept, or who acts without an account
    email: str  # beside a name
    target: Target
    recorded: dict[str, Any]  # its details as they are kept
    details: dict[str, Any]  # and with the names of the projects and workflows among them


def _conditions(db: Session, filters: Filters, zone: tzinfo) -> list[Any]:
    found: list[Any] = []
    if filters.who:
        name, email = fold(filters.who), filters.who.lower()
        people = [user.id for user in db.execute(select(User.id, User.name, User.email))
                  if name in fold(user.name) or email in user.email]
        found.append(or_(AuditEvent.actor_id.in_(people), AuditEvent.actor_email.contains(email, autoescape=True)))
    if filters.area:
        found.append(AuditEvent.action.in_(audit_words.OF_AREA[filters.area]))
    if filters.ip:
        found.append(AuditEvent.ip.startswith(filters.ip, autoescape=True))
    if filters.since is not None:
        found.append(AuditEvent.at >= midnight(filters.since, zone))
    if filters.until is not None:
        found.append(AuditEvent.at < midnight(filters.until + timedelta(days=1), zone))
    return found


def _query(conditions: list[Any]) -> Any:
    return select(AuditEvent).where(*conditions).order_by(AuditEvent.at.desc(), AuditEvent.id.desc())


def page(db: Session, actor: User, filters: Filters, zone: tzinfo, *, page: int = 1) -> Page:
    """One page of the log, filtered; for the admins of the instance only (Forbidden otherwise)."""
    require_admin(actor, LOG_FORBIDDEN)
    conditions = _conditions(db, filters, zone)
    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*conditions)) or 0
    shown, pages = shown_page(total, page)
    rows = db.scalars(_query(conditions).limit(PAGE_SIZE).offset((shown - 1) * PAGE_SIZE))
    return Page(items=_events(db, actor, rows), total=total, page=shown, pages=pages)


def every_event(db: Session, actor: User, filters: Filters, zone: tzinfo) -> Iterator[Event]:
    """Every event the filters match, the newest first, read in batches (the download)."""
    require_admin(actor, LOG_FORBIDDEN)
    for batch in db.scalars(_query(_conditions(db, filters, zone)).execution_options(yield_per=500)).partitions():
        yield from _events(db, actor, batch)


def by_number(db: Session, numbers: Sequence[int]) -> list[Event]:
    """These events, the oldest first (logship.rows and log_rotation: no person asks)."""
    return _events(db, None, db.scalars(select(AuditEvent).where(AuditEvent.id.in_(numbers)).order_by(AuditEvent.id)))


def _named_in(row: AuditEvent) -> dict[str, tuple[str, str]]:
    """The details that hold the number of a project or a workflow: {detail: (kind, number)}."""
    moved = {"from": "project", "to": "project"} if row.action == "workflow.moved" else {}
    kinds = {"project": "project", "workflow": "workflow", **moved}
    return {name: (kinds[name], str(value)) for name, value in (row.details or {}).items()
            if name in kinds and isinstance(value, int) and not isinstance(value, bool)}


def _events(db: Session, viewer: User | None, rows: Iterable[AuditEvent]) -> list[Event]:
    """The events with the names of who acted and of what they are about, a query for each kind."""
    rows = list(rows)
    wanted: dict[str, set[str]] = defaultdict(set, user={str(row.actor_id) for row in rows})
    for row in rows:
        wanted[row.target_type or ""].add(row.target_id or "")
        for kind, number in _named_in(row).values():
            wanted[kind].add(number)
    known: dict[str, dict[str, Any]] = {}
    for kind in TABLES:
        known[kind] = _rows_there(db, kind, wanted[kind])
        if kind == "execution":
            wanted["workflow"] |= {str(run.workflow_id) for run in known[kind].values()}
        elif kind == "credential":
            wanted["project"] |= {str(credential.project_id) for credential in known[kind].values()}
    return [_event(row, known, viewer) for row in rows]


def _event(row: AuditEvent, known: dict[str, dict[str, Any]], viewer: User | None) -> Event:
    recorded = strict_json.whole_data(row.details or {})
    named = dict(recorded)
    for name, (kind, number) in _named_in(row).items():
        one = known[kind].get(number)
        named[name] = _name_of(kind, one, viewer) if one is not None else f"#{number}"
    return Event(row, *_who(row, known["user"].get(str(row.actor_id))), _target(row, known, viewer), recorded, named)


def _name_of(kind: str, one: Any, viewer: User | None) -> str:
    return projects.label(one, viewer) if kind == "project" else one.name


def _rows_there(db: Session, kind: str, ids: set[str]) -> dict[str, Any]:
    """The rows of the kind that are there now, by their ids as the events have them."""
    table = TABLES[kind]
    numbers = {whole(one, 1, projects.MAX_ID) for one in ids} - {None}
    if not numbers:
        return {}
    query = select(table).where(table.id.in_(numbers))
    if table is Project:
        query = query.options(joinedload(Project.owner))
    return {str(one.id): one for one in db.scalars(query)}


def _who(row: AuditEvent, account: User | None) -> tuple[str, str]:
    if account is not None:
        return account.name, account.email
    if row.actor_id is None and row.actor_email in audit_words.NOBODY:
        return i18n.translate(audit_words.NOBODY[row.actor_email]), ""
    return row.actor_email or f"#{row.actor_id}", ""


def _target(row: AuditEvent, known: dict[str, dict[str, Any]], viewer: User | None) -> Target:
    """What the event is about, with the page it has while neither it nor what it is in is in the trash."""
    kind, number, details = row.target_type or "", row.target_id or "", row.details or {}
    label, one = audit_words.TARGETS.get(kind, kind), known.get(kind, {}).get(number)
    if one is None:
        said = details.get("id" if kind == "custom_step" else "name")
        return Target(label, strict_json.whole(str(said or (f"#{number}" if kind in TABLES else number))))
    if kind == "execution":
        holder, page = known["workflow"].get(str(one.workflow_id)), f"/workflows/{one.workflow_id}/runs/{number}"
    elif kind == "credential":
        holder, page = known["project"].get(str(one.project_id)), f"/credentials/{number}"
    else:
        holder, page = one, {"project": f"/projects/{number}", "workflow": f"/workflows/{number}", "group": f"/groups?group={number}"}.get(kind)
    there = holder is not None and getattr(holder, "deleted_at", None) is None
    return Target(label, f"#{number}" if kind == "execution" else _name_of(kind, one, viewer), page if there else None)


# The log as text: its download, and the files the rotation makes of it (log_rotation.py)
COLUMNS = ("time (UTC)", "who", "email", "event", "about", "id", "name", "client", "details", "who id", "number")


def line_of(event: Event, mask: Callable[[str], str] = str) -> tuple[str, ...]:
    """The e-mail address is the one of then. No event is written with a secret; one of an older Flowyard may have the password
    of an address: `mask` hides it."""
    row = event.row
    return (f"{row.at:%Y-%m-%d %H:%M:%S}", event.who, row.actor_email or event.email, row.action, row.target_type or "",
            row.target_id or "", event.target.name, row.ip or "", mask(json.dumps(event.recorded, ensure_ascii=False)),
            str(row.actor_id or ""), str(row.id))


def words_of(action: str) -> str:
    """What the event is called, in the reader's language; the code of one an older or a newer Flowyard recorded."""
    return i18n.translate(audit_words.WORDS.get(action, action))


def _text(value: Any) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return i18n.translate(YES if value else NO)
    if isinstance(value, list):
        return ", ".join(str(one.get("name") or one) if isinstance(one, dict) else _text(one) for one in value) or "—"
    return json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else str(value)


def _changes(details: dict[str, Any]) -> Iterator[tuple[str, Any, Any]]:
    """(what, from, to) of each value the event says to have changed, however it says so."""
    before, after, changes = details.get("from"), details.get("to"), details.get("changes")
    if isinstance(before, dict) or isinstance(after, dict):  # {"from": {name: value}, "to": {…}}
        before, after = before if isinstance(before, dict) else {}, after if isinstance(after, dict) else {}
        for name in {**before, **after}:
            yield name, before.get(name), after.get(name)
    elif "from" in details:
        yield "", before, after
    if isinstance(changes, dict):  # {"changes": {name: {"from": value, "to": value}}}
        for name, change in changes.items():
            if isinstance(change, dict):
                yield name, change.get("from"), change.get("to")


def details_of(details: dict[str, Any] | None) -> list[str]:
    """What else the event says, for the page: "role: viewer → editor". The numbers of rows, the name, which stands beside
    it, and what is empty are left to the download."""
    details = dict(details or {})
    changes = list(_changes(details))
    said = [f"{_label(name)}{_text(before)} → {_text(after)}" for name, before, after in changes]
    if changes:  # the others that changed: a secret among them is never said how
        shown = {name for name, _before, _after in changes}
        details = {name: value for name, value in details.items() if name not in ("from", "to", "changes")}
        if isinstance(details.get("changed"), list):
            details["changed"] = [name for name in details["changed"] if name not in shown]
    said += [f"{_label(name)}{_text(value)}" for name, value in details.items()
             if name != "name" and value not in (None, "", [], {}) and not (name in NUMBERS and isinstance(value, int))]
    return [one if len(one) <= MAX_DETAIL else one[:MAX_DETAIL] + "…" for one in said]


def _label(name: str) -> str:
    return f"{i18n.translate(audit_words.DETAILS.get(name, name))}: " if name else ""
