# SPDX-License-Identifier: AGPL-3.0-or-later
"""The requests of the step Approval and the runs that wait for them (plan 35; spec
2026-12-04-flowyard-approval-design.md, 2-3).

- open(): a request of a running run, with a random token (only its SHA-256 hash is kept) for the link.
- When the walk pauses, the worker stores its snapshot here and the run is `waiting` (queue.pause_owned).
- answer() (the first wins), and due() (the end of validity, the time of the reminder) set why the run is to wake
  and put it back in the queue; each in one conditional UPDATE, so a request never wakes its run twice.
- A run that ends closes its requests and drops their snapshots (close_for_run, from queue._end and queue.cancel).

The functions write in the caller's session; the caller commits."""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import String, cast, select, update
from sqlalchemy.orm import Session

from ..i18n_keys import N_
from ..models import Approval, Execution

NO_PUBLIC_URL = N_("Set FLOWYARD_PUBLIC_URL: a request's link needs the address people use.")
MODES = ("link", "signed_in")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def link(public_origin: str, token: str, kind: str = "approval") -> str:
    """The address of a request: Approval's answer page, or the form a run waits for (plan 49)."""
    return f"{public_origin}/{'fill' if kind == 'form' else 'approval'}/{token}"


def open(db: Session, execution_id: int, node_id: str, *, mode: str, approvers: list[str],  # noqa: A001 - the verb
         comment_on: bool, valid_for: timedelta | None, remind_after: timedelta | None, now: datetime,
         title: str = "", text: str = "", kind: str = "approval", form: dict[str, Any] | None = None) -> str:
    """A request of the run at its step `node_id`; its token (for the link), never kept as it is. `kind` "form"
    (plan 49): the page shows `form` instead of Approve and Reject."""
    token = secrets.token_urlsafe(32)
    db.add(Approval(execution_id=execution_id, node_id=node_id, token_hash=_hash(token),
                    mode=mode if mode in MODES else "link", title=title[:2000], text=text[:20000],
                    approvers=list(approvers), comment_on=bool(comment_on),
                    created_at=now, valid_until=now + valid_for if valid_for else None,
                    remind_at=now + remind_after if remind_after else None, reminded=False, state="open",
                    kind="form" if kind == "form" else "approval", form=form if kind == "form" else None))
    db.flush()
    return token


def by_token(db: Session, token: str) -> Approval | None:
    return db.scalar(select(Approval).where(Approval.token_hash == _hash(token))) if token else None


def waking_of(db: Session, execution_id: int) -> Approval | None:
    """The request whose answer, end or reminder is to wake the run now, if any."""
    return db.scalar(select(Approval).where(Approval.execution_id == execution_id, Approval.wake_reason.is_not(None))
                     .order_by(Approval.id.desc()).limit(1))


def waiting_of(db: Session, execution_id: int) -> Approval | None:
    """The open request the run waits for, if any."""
    return db.scalar(select(Approval).where(Approval.execution_id == execution_id, Approval.state == "open")
                     .order_by(Approval.id.desc()).limit(1))


def store(db: Session, execution_id: int, snapshot: dict[str, Any], box: Any) -> None:
    """Keep the paused walk's snapshot with the request of its step, encrypted as credentials are (its items may
    carry what a credential gave a step)."""
    packed = box.encrypt(json.dumps(snapshot, separators=(",", ":"), default=str)).encode()
    db.execute(update(Approval).where(Approval.execution_id == execution_id, Approval.node_id == snapshot["node_id"],
                                      Approval.state.in_(("open", "answered", "expired")))
               .values(snapshot=packed).execution_options(synchronize_session=False))


def snapshot_of(approval: Approval, box: Any) -> dict[str, Any]:
    return json.loads(box.decrypt(approval.snapshot.decode())) if approval.snapshot else {}


def wake_of(approval: Approval) -> dict[str, Any]:
    """Why the paused step runs again, as StepContext.wake."""
    return {"reason": approval.wake_reason, "answer": approval.answer, "by": approval.answered_by,
            "at": approval.answered_at.isoformat() if approval.answered_at else None, "comment": approval.comment,
            "values": approval.values}


def taken(db: Session, approval_id: int) -> None:
    """The wake was read by the worker that resumes the run."""
    db.execute(update(Approval).where(Approval.id == approval_id).values(wake_reason=None)
               .execution_options(synchronize_session=False))


def requeue(db: Session, execution_id: int, now: datetime) -> bool:
    """A waiting run back in the queue (to be resumed); False when it is not waiting (running a reminder now: it
    looks again when it pauses)."""
    return bool(db.execute(update(Execution).where(Execution.id == execution_id, Execution.status == "waiting")
                           .values(status="queued", queued_at=now).execution_options(synchronize_session=False))
                .rowcount)


def requeue_if_woken(db: Session, execution_id: int, now: datetime) -> None:
    """After a pause: a request answered (or expired) while the run worked wakes it at once."""
    if waking_of(db, execution_id) is not None:
        requeue(db, execution_id, now)


def answer(db: Session, approval_id: int, *, answer: Literal["approved", "rejected", "filled"], by: str,  # noqa: A002
           comment: str | None, now: datetime, values: dict[str, Any] | None = None) -> bool:
    """The answer to an open request, and its run woken; False when it is no longer open (the first answer wins)."""
    row = db.execute(select(Approval.execution_id).where(Approval.id == approval_id)).one_or_none()
    taken_now = bool(row) and bool(db.execute(
        update(Approval).where(Approval.id == approval_id, Approval.state == "open")
        .values(state="answered", answer=answer, answered_by=by, answered_at=now, comment=comment,
                values=values, wake_reason="answered").execution_options(synchronize_session=False)).rowcount)
    if taken_now:
        requeue(db, row.execution_id, now)
    return taken_now


def fill(db: Session, approval_id: int, *, values: dict[str, Any], by: str, now: datetime) -> bool:
    """A form's values (plan 49), its run woken; False when it is no longer open (the first send wins)."""
    return answer(db, approval_id, answer="filled", by=by, comment=None, now=now, values=values)


def due(db: Session, now: datetime) -> list[int]:
    """Requests past their validity expire, those past their reminder's time remind (once); their runs woken. The
    ids of the runs put back in the queue."""
    woken: list[int] = []
    expired = db.execute(select(Approval.id, Approval.execution_id).where(
        Approval.state == "open", Approval.valid_until.is_not(None), Approval.valid_until <= now)).all()
    for approval_id, execution_id in expired:
        if db.execute(update(Approval).where(Approval.id == approval_id, Approval.state == "open")
                      .values(state="expired", wake_reason="expired").execution_options(synchronize_session=False)
                      ).rowcount and requeue(db, execution_id, now):
            woken.append(execution_id)
    reminders = db.execute(select(Approval.id, Approval.execution_id).where(
        Approval.state == "open", Approval.reminded.is_(False), Approval.remind_at.is_not(None),
        Approval.remind_at <= now, Approval.wake_reason.is_(None))).all()
    for approval_id, execution_id in reminders:
        if db.execute(update(Approval).where(Approval.id == approval_id, Approval.reminded.is_(False),
                                             Approval.state == "open")
                      .values(reminded=True, wake_reason="remind").execution_options(synchronize_session=False)
                      ).rowcount and requeue(db, execution_id, now):
            woken.append(execution_id)
    return woken


def close_for_run(db: Session, execution_id: int) -> None:
    """A run ended: its open requests close, and no snapshot is kept any more."""
    db.execute(update(Approval).where(Approval.execution_id == execution_id, Approval.state == "open")
               .values(state="closed").execution_options(synchronize_session=False))
    db.execute(update(Approval).where(Approval.execution_id == execution_id)
               .values(snapshot=None, wake_reason=None).execution_options(synchronize_session=False))


ASKING = ("approval", "formWait")  # the steps whose `approvers` name accounts and groups by number


def forget(db: Session, *, user_id: int | None = None, group_id: int | None = None) -> None:
    """An account or a group deleted for good is named nowhere any more: not by a request still open, not by a step
    of a version or a draft that asks people (ASKING: Approval and Form). SQLite gives a new row the number of the
    deleted highest one: security audit of 12. 12., the account made next answered the deleted one's requests, and
    those of every later run. As failure_actions.forget for the actions on failure; a run already queued goes by its
    own copy of the steps, so whoever answers must also have been there when it was queued (approval_pages)."""
    from ..models import WorkflowDraft, WorkflowVersion  # they read the workflows

    mark = f"user-{user_id}" if user_id is not None else f"group-{group_id}"
    for request in db.scalars(select(Approval).where(Approval.state == "open")):
        if mark in (request.approvers or []):
            request.approvers = [one for one in request.approvers if one != mark]
    for kind in (WorkflowVersion, WorkflowDraft):
        for held in db.scalars(select(kind).where(cast(kind.definition, String).like(f"%{mark}%"))).all():
            changed, touched = copy.deepcopy(held.definition), False
            for node in changed.get("nodes", []):
                params = node.get("params")
                if node.get("type") in ASKING and isinstance(params, dict) \
                        and isinstance(params.get("approvers"), list) and mark in params["approvers"]:
                    params["approvers"] = [one for one in params["approvers"] if one != mark]
                    touched = True
            if touched:
                held.definition = changed
