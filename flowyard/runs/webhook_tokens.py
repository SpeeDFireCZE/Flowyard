# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tokens of Webhook steps that require one (plan 28, Task 3; the owner, 30. 11.: the author turns it on at
the step, and the step shows its tokens). Flowyard makes them (`fy_wh_` and 32 random
bytes), one for production and one for UAT and the test address, keeps them encrypted outside the definition,
shows them to the workflow's editors, and compares a call's `Authorization: Bearer` with them in constant time."""
from __future__ import annotations

import hmac
import re
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit
from ..db import added
from ..definitions import MAX_STEPS
from ..i18n_keys import N_
from ..models import User, WebhookToken, Workflow, utcnow
from ..projects import FieldProblem, Invalid, NotFound
from ..secret_box import SecretBox, SecretBoxError
from . import step_keeps

ENVIRONMENTS = ("production", "uat")
PREFIX = "fy_wh_"
TOO_MANY = N_("This workflow has too many tokens.")
MAX_TOKENS = 2 * MAX_STEPS  # a workflow's steps × two environments (review of plan 28, minor 7)
WHICH = N_("Choose production or UAT.")
BEARER = re.compile(r"\s*(\S+)\s+(\S+)\s*")


def _rows(db: Session, workflow_id: int, node_id: str) -> list[WebhookToken]:
    return list(db.scalars(select(WebhookToken).where(WebhookToken.workflow_id == workflow_id,
                                                      WebhookToken.node_id == node_id)))


def _row(db: Session, workflow_id: int, node_id: str, environment: str) -> WebhookToken | None:
    """The step's token for the address called: production's for production, UAT's for UAT and the test address."""
    return db.scalar(select(WebhookToken).where(
        WebhookToken.workflow_id == workflow_id, WebhookToken.node_id == node_id,
        WebhookToken.environment == ("production" if environment == "production" else "uat")))


def tokens(db: Session, box: SecretBox, actor: User, workflow_id: int, node_id: Any) -> dict[str, str]:
    """The step's tokens by environment, for an editor of the workflow (none made yet: {})."""
    step_keeps.editable(db, actor, workflow_id, node_id)
    found = {}
    for row in _rows(db, workflow_id, node_id):
        try:
            found[row.environment] = box.decrypt(row.token_encrypted)
        except SecretBoxError:
            continue  # the instance's key it was made with is gone: New token makes another
    return found


def _room(db: Session, workflow_id: int, more: int) -> None:
    """Refuse `more` new rows past a workflow's cap (an editor could name steps that are none)."""
    held = db.scalar(select(func.count()).select_from(WebhookToken).where(WebhookToken.workflow_id == workflow_id)) or 0
    if more and held + more > MAX_TOKENS:
        raise Invalid([FieldProblem(None, TOO_MANY)])


def _new_token(box: SecretBox) -> tuple[str, str]:
    token = PREFIX + secrets.token_urlsafe(32)
    return token, box.encrypt(token)


def ensure(db: Session, box: SecretBox, actor: User, workflow_id: int, node_id: Any, *,
           ip: str | None = None) -> dict[str, str]:
    """The step's tokens, those missing made (the switch turned on, a copy of a workflow): two windows or two
    editors asking at once keep one pair, and each is told the pair kept (review of plan 28, I4)."""
    workflow = step_keeps.editable(db, actor, workflow_id, node_id)
    have = {row.environment for row in _rows(db, workflow.id, node_id)}
    missing = [environment for environment in ENVIRONMENTS if environment not in have]
    _room(db, workflow.id, len(missing))
    for environment in missing:
        if added(db, WebhookToken(workflow_id=workflow.id, node_id=node_id, environment=environment,
                                  token_encrypted=_new_token(box)[1], created_by=actor.id)):
            audit.record(db, "webhook_token.made", actor=actor, target_type="workflow", target_id=workflow.id,
                         details={"step": node_id, "environment": environment}, ip=ip)
    return tokens(db, box, actor, workflow.id, node_id)


def token_for(db: Session, box: SecretBox, workflow_id: int, node_id: str, environment: str) -> str:
    """The step's token of an environment, made when missing, for Flowyard itself (plan 70: the address it registers
    in Jira); no person's rights are asked, so only Flowyard's own code calls it. Audited as made by nobody."""
    row = _row(db, workflow_id, node_id, environment)
    if row is not None:
        try:
            return box.decrypt(row.token_encrypted)
        except SecretBoxError:
            db.delete(row)  # the key it was made with is gone: a new one below
            db.flush()
    _room(db, workflow_id, 1)
    token, encrypted = _new_token(box)
    if not added(db, WebhookToken(workflow_id=workflow_id, node_id=node_id, environment=environment,
                                  token_encrypted=encrypted)):
        made = _row(db, workflow_id, node_id, environment)  # made meanwhile by another request: that one
        if made is None:
            raise NotFound()  # or the workflow was deleted for good meanwhile
        return box.decrypt(made.token_encrypted)
    audit.record(db, "webhook_token.made", actor=None, target_type="workflow", target_id=workflow_id,
                 details={"step": node_id, "environment": environment})
    return token


def renew(db: Session, box: SecretBox, actor: User, workflow_id: int, node_id: Any, environment: str, *,
          ip: str | None = None) -> str:
    """A new token of the step for `environment`, made or in place of the old one (which stops working)."""
    if environment not in ENVIRONMENTS:
        raise Invalid([FieldProblem("environment", WHICH)])
    workflow = step_keeps.editable(db, actor, workflow_id, node_id)
    token, encrypted = _new_token(box)
    held = select(WebhookToken).where(  # until the end: two New tokens at once go one after the other
        WebhookToken.workflow_id == workflow.id, WebhookToken.node_id == node_id,
        WebhookToken.environment == environment).with_for_update()
    row = db.scalar(held)
    if row is None:
        _room(db, workflow.id, 1)
        row = WebhookToken(workflow_id=workflow.id, node_id=node_id, environment=environment, token_encrypted=encrypted)
        if not added(db, row):  # made meanwhile by another request
            row = db.scalar(held)
    row.token_encrypted, row.created_by, row.created_at = encrypted, actor.id, utcnow()
    db.flush()
    audit.record(db, "webhook_token.renewed", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"step": node_id, "environment": environment}, ip=ip)
    return token


def matches(db: Session, box: SecretBox, workflow_id: int, node_id: str, environment: str,
            header: str | None) -> bool:
    """Whether `header` (Authorization) is `Bearer` (in any case) and the step's token for the address called:
    production's for the production address, UAT's for the UAT and the test address. No token made: False."""
    found = BEARER.fullmatch(header or "")
    if found is None or found.group(1).lower() != "bearer":
        return False
    return matches_token(db, box, workflow_id, node_id, environment, found.group(2))


def matches_token(db: Session, box: SecretBox, workflow_id: int, node_id: str, environment: str, given: str) -> bool:
    """Whether `given` is the step's token for the address called (production's for production, UAT's for UAT and
    the test address): a Jira: event step's comes in the address's query (plan 70). No token made: False."""
    if not given:
        return False
    row = _row(db, workflow_id, node_id, environment)
    if row is None:
        return False
    try:
        kept = box.decrypt(row.token_encrypted)
    except SecretBoxError:
        return False
    return bool(kept) and hmac.compare_digest(given.encode(), kept.encode())


def tidy(db: Session, actor: User, workflow: Workflow, started_from: datetime, *, ip: str | None = None) -> None:
    """After a save: the tokens of steps that are gone."""
    gone = step_keeps.left_behind(db, workflow, WebhookToken, WebhookToken.created_at, started_from)
    if not gone:
        return
    for row in gone:
        db.delete(row)
    db.flush()
    audit.record(db, "webhook_token.removed", actor=actor, target_type="workflow", target_id=workflow.id,
                 details={"steps": sorted({row.node_id for row in gone})}, ip=ip)
