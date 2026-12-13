# SPDX-License-Identifier: AGPL-3.0-or-later
"""The webhooks of Jira: event steps, registered in Jira by Flowyard (plan 70; the owner, 8. 12.: the webhook made by
Flowyard where the credential may, by hand where not).

A reconcile compares what the environments that are on want (a webhook for each Jira: event step of their version,
with its events, its JQL and the address with the step's token) with the rows of JiraWebhook (one a step and
environment), and makes them agree: a webhook missing is registered (Jira Cloud signs its calls with a secret of the
registration's own), one changed or no longer wanted is removed (a removal Jira does not take is kept and tried again;
one whose credential can no longer be read is said, to be removed by hand), a step without a credential or without the
public address, or whose credential Jira refuses the rights, is set up by hand; one Jira refuses as wrong waits for the
step to change. The credential is read with the rights of who saved the version, as a run would; nothing secret is
kept in a row but the signing secret, encrypted.

The review of plans 69-73: a pass first decides in one short transaction what each row needs and claims the rows it
will call Jira for (a conditional UPDATE of `claimed_until`, so two servers never work on the same step); then it calls
Jira outside any transaction (a slow Jira never holds the database: SQLite's lock) and writes each outcome in a short
one. Before a registration it removes the webhooks Jira already has at the step's address (one an earlier pass made
but never heard back of), so a lost answer never makes a second webhook. It runs in a thread of the server every
POLL_SECONDS, never in a request: Jira may be slow."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import authors, instance_settings, maintenance
from ..credentials import runtime
from ..db import savepoint
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import JiraWebhook, User, Workflow, utcnow
from ..nodes.services import jira_api, jira_trigger
from ..secret_box import SecretBox
from . import webhook_tokens
from .start import switched_on

log = logging.getLogger("flowyard.runs")

POLL_SECONDS = 30.0
TIMEOUT = 10.0
CLAIM = timedelta(seconds=120)  # longer than a step's calls: the webhooks at its address, removals, the registration
NO_PUBLIC_ADDRESS = N_("Flowyard has no public address (FLOWYARD_PUBLIC_URL), so Jira cannot call it.")
NO_CREDENTIAL = N_("Choose a Jira credential of an administrator for Flowyard to register the webhook, or set it up "
                   "by hand.")
NO_EVENTS = N_("Tick at least one event for Jira to call.")
LEFT_IN_JIRA = N_("Flowyard cannot read the credential to remove webhook {jira_id} from Jira: remove it there by hand, "
                  "then choose Forget.")
UNFINISHED = N_("Flowyard could not finish it; it tries again.")
# The credential cannot be read: gone, or no longer one this workflow may use
UNREADABLE = (runtime.NOT_THERE, runtime.NOT_FOR_THIS_WORKFLOW)


class _Want:
    """What one step of one environment wants registered."""

    def __init__(self, workflow: Workflow, environment: str, node: dict[str, Any], user_id: int | None,
                 address: str | None, token: str | None) -> None:
        params = node.get("params") or {}
        self.workflow_id, self.name = workflow.id, workflow.name
        self.environment, self.node_id, self.user_id = environment, node["id"], user_id
        self.credential_id = (node.get("credentials") or {}).get("jira")
        self.events = [one.strip() for one in str(params.get("events") or "").split(",")
                       if one.strip() in jira_trigger.EVENTS]
        self.jql = str(params.get("jql") or "").strip()
        self.address, self.token = address, token
        self.fingerprint = hashlib.sha256(json.dumps(
            [self.events, self.jql, address, self.credential_id], sort_keys=True).encode()).hexdigest()


@dataclass
class _Job:
    """A call of Jira a pass claimed: a row's registration or removal."""

    row_id: int
    kind: str  # register or remove
    credential_id: Any
    user_id: Any
    environment: str
    workflow_id: int | None
    jira_id: str | None = None
    want: _Want | None = None


def _address(public_origin: str | None, environment: str, path: str, token: str) -> str | None:
    if not public_origin:
        return None
    prefix = "webhook" if environment == "production" else "webhook-uat"
    return f"{public_origin}/{prefix}/{path.strip().strip('/')}?token={token}"


def _wanted(db: Session, box: SecretBox, public_origin: str | None) -> dict[tuple[int, str, str], _Want]:
    found: dict[tuple[int, str, str], _Want] = {}
    for workflow, environment, version in switched_on(db):
        for node in version.definition.get("nodes", []):
            if node.get("type") != "jiraTrigger" or (node.get("settings") or {}).get("disabled"):
                continue
            path = str((node.get("params") or {}).get("path") or "")
            if not path.strip():
                continue
            try:
                token = webhook_tokens.token_for(db, box, workflow.id, node["id"], environment)
            except Exception:  # noqa: BLE001 - this one waits; the others are reconciled
                log.warning("the token of Jira step %s of workflow %s could not be made", node.get("id"), workflow.id,
                            exc_info=True)
                continue
            found[(workflow.id, node["id"], environment)] = _Want(
                workflow, environment, node, version.saved_by, _address(public_origin, environment, path, token), token)
    return found


def _api(db: Session, credential_id: Any, user_id: Any, environment: str, workflow_id: int | None,
         box: SecretBox) -> jira_api.JiraApi:
    person: Any = db.get(User, user_id) if isinstance(user_id, int) else None
    workflow = db.get(Workflow, workflow_id) if person is None and workflow_id is not None else None
    if workflow is not None:  # the author deleted since: the project, in the role kept (plan 82)
        person = authors.of_version(db, workflow, workflow.production_version if environment == "production"
                                    else workflow.uat_version)
    values = runtime.values_for(db, box, person, environment, credential_id, workflow_id, for_run=True)
    # the guard's own list (the internal hosts the administrator allowed), as a run's calls: never the credential's
    # host, which would let a credential name any internal address (review of plans 69-73, critical 1)
    return jira_api.JiraApi(values, timeout=TIMEOUT, allowed=instance_settings.http_allowed_hosts(db))


def _problem(error: StepFailed) -> dict[str, Any]:
    return {"message": error.message, "values": {key: str(value)[:300] for key, value in error.values.items()}}


def _said(message: str, **values: Any) -> dict[str, Any]:
    return {"message": message, "values": {key: str(value) for key, value in values.items()}}


def _fresh(row: JiraWebhook, want: _Want) -> None:
    """The row made to register what the step wants now: nothing of an earlier registration kept."""
    row.credential_id, row.user_id, row.fingerprint = want.credential_id, want.user_id, want.fingerprint
    row.jira_id, row.signed, row.signing_secret, row.signature_seen = None, False, None, False
    row.state, row.problem = "pending", None
    if want.address is None:
        row.state, row.problem = "manual", _said(NO_PUBLIC_ADDRESS)
    elif want.credential_id is None:
        row.state, row.problem = "manual", _said(NO_CREDENTIAL)
    elif not want.events:
        row.state, row.problem = "refused", _said(NO_EVENTS)


def _claimed(db: Session, row_id: int, now: Any) -> bool:
    """Whether this server takes the row for CLAIM (no other server holds it)."""
    return bool(db.execute(update(JiraWebhook).where(
        JiraWebhook.id == row_id, or_(JiraWebhook.claimed_until.is_(None), JiraWebhook.claimed_until < now))
        .values(claimed_until=now + CLAIM).execution_options(synchronize_session=False)).rowcount)


def _plan(db: Session, box: SecretBox, public_origin: str | None) -> list[_Job]:
    """What each row needs; the rows to call Jira for claimed. One short transaction, no call of Jira."""
    now = utcnow()
    wanted = _wanted(db, box, public_origin)
    jobs: list[_Job] = []
    seen: set[tuple[int, str, str]] = set()
    for row in list(db.scalars(select(JiraWebhook))):
        key = (row.workflow_id, row.node_id, row.environment)
        want = wanted.get(key)  # type: ignore[arg-type]
        seen.add(key)  # type: ignore[arg-type]
        if row.state == "removing" or want is None or want.fingerprint != row.fingerprint:
            if row.jira_id is not None:  # in Jira: removed first; registered anew by a later pass
                if row.state != "removing":
                    row.state, row.problem = "removing", None
                if _claimed(db, row.id, now):
                    jobs.append(_Job(row.id, "remove", row.credential_id, row.user_id, row.environment,
                                     row.workflow_id, jira_id=row.jira_id))
                continue
            if want is None:
                db.delete(row)
                continue
            _fresh(row, want)
        elif want.user_id != row.user_id and want.user_id is not None:
            row.user_id = want.user_id  # who saved the newest version reads the credential (the same: fingerprint)
        if row.state == "pending" and _claimed(db, row.id, now):
            jobs.append(_Job(row.id, "register", row.credential_id, row.user_id, row.environment, row.workflow_id,
                             want=want))
    for key, want in wanted.items():
        if key in seen:
            continue
        row = JiraWebhook(workflow_id=want.workflow_id, node_id=want.node_id, environment=want.environment,
                          state="pending", fingerprint=want.fingerprint, claimed_until=now + CLAIM)
        _fresh(row, want)
        try:
            with savepoint(db):
                db.add(row)
                db.flush()
        except IntegrityError:  # another server made it meanwhile: its own
            continue
        if row.state == "pending":
            jobs.append(_Job(row.id, "register", row.credential_id, row.user_id, row.environment, row.workflow_id,
                             want=want))
    db.flush()
    return jobs


def _register(api: jira_api.JiraApi, want: _Want, box: SecretBox) -> dict[str, Any]:
    """Register the step's webhook in Jira; what the row records of it."""
    for stray in api.webhooks_at(want.address or ""):  # an earlier pass's, whose answer was lost: never a second one
        api.remove_webhook(stray)
    secret = secrets.token_urlsafe(32)
    jira_id = api.register_webhook(f"Flowyard: {want.name}"[:200], want.address or "", want.events, want.jql, secret)
    return {"state": "registered", "jira_id": jira_id, "signed": api.cloud, "problem": None,
            "signing_secret": box.encrypt(secret) if api.cloud else None, "signature_seen": False}


def _outcome(job: _Job, box: SecretBox, database: Any) -> dict[str, Any] | None:
    """Call Jira for the job, outside any transaction; what to record (None: the row goes)."""
    try:
        with database.session() as db:  # the credential read, then the transaction ends before Jira is called
            api = _api(db, job.credential_id, job.user_id, job.environment, job.workflow_id, box)
        if job.kind == "register":
            return _register(api, job.want, box)  # type: ignore[arg-type]
        api.remove_webhook(job.jira_id or "")
        return None
    except StepFailed as failed:
        status = failed.values.get("status")
        if job.kind == "remove":
            if status == 404:  # gone from Jira already
                return None
            if failed.message in UNREADABLE:  # nobody can remove it now: said, kept until forgotten
                return {"state": "removing", "problem": _said(LEFT_IN_JIRA, jira_id=job.jira_id)}
            return {"state": "removing", "problem": _problem(failed)}
        if status in (401, 403) or failed.message in UNREADABLE:
            return {"state": "manual", "problem": _problem(failed)}
        if isinstance(status, int) and 400 <= status < 500:  # Jira says it is wrong: waits for the step to change
            return {"state": "refused", "problem": _problem(failed)}
        return {"state": "pending", "problem": _problem(failed)}
    except Exception:  # noqa: BLE001 - this step waits for the next pass; the others go on
        log.warning("the webhook in Jira of step %s could not be %s", job.row_id,
                    "registered" if job.kind == "register" else "removed", exc_info=True)
        return {"state": "pending" if job.kind == "register" else "removing", "problem": _said(UNFINISHED)}


def _record(database: Any, job: _Job, outcome: dict[str, Any] | None) -> None:
    with database.session() as db:
        row = db.get(JiraWebhook, job.row_id)
        if row is None:
            return
        if outcome is None:
            db.delete(row)
        else:
            for name, value in outcome.items():
                setattr(row, name, value)
            row.claimed_until = None
        db.commit()


def reconcile(database: Any, *, box: SecretBox, public_origin: str | None) -> None:
    """Make the webhooks in Jira what the environments that are on want (the module's docstring). `database`: what
    gives sessions (flowyard.db.Database)."""
    if maintenance.on():  # the database moves (plan 48)
        return
    with database.session() as db:
        jobs = _plan(db, box, public_origin)
        db.commit()
    for job in jobs:
        _record(database, job, _outcome(job, box, database))


def _version_holds(workflow: Workflow, environment: str, node_id: str) -> bool:
    version = workflow.production_version if environment == "production" else workflow.uat_version
    return version is not None and any(node.get("id") == node_id and node.get("type") == "jiraTrigger"
                                       for node in version.definition.get("nodes", []))


def states(db: Session, viewer: Any, workflow_id: int, node_id: str) -> dict[str, dict[str, Any]]:
    """The step's webhook in each environment, for its window (plan 70): off (the environment is), unsaved (on, but its
    version does not hold this step yet), waiting (not reconciled yet), registered, manual, refused, pending or
    removing, with Jira's last refusal in the reader's words. NotFound for one who does not see the workflow."""
    from .. import i18n, workflows

    workflow = workflows.get_visible(db, viewer, workflow_id)
    rows = {row.environment: row for row in db.scalars(select(JiraWebhook).where(
        JiraWebhook.workflow_id == workflow.id, JiraWebhook.node_id == node_id))}
    found = {}
    for environment, on in (("production", workflow.production_active), ("uat", workflow.uat_active)):
        row = rows.get(environment)
        if row is None:
            state = "off" if not on else "waiting" if _version_holds(workflow, environment, node_id) else "unsaved"
            found[environment] = {"state": state, "problem": None}
        else:
            problem = row.problem
            said = i18n.translate_with(problem["message"], None, **problem.get("values", {})) if problem else None
            found[environment] = {"state": row.state, "problem": said}
    return found


def forget(db: Session, editor: Any, workflow_id: int, node_id: str, environment: str, *,
           ip: str | None = None) -> bool:
    """Drop a webhook Flowyard could not remove from Jira, once the editor removed it there by hand; False when there
    is none to forget. NotFound for one who does not see the workflow, Forbidden for one who may not edit it."""
    from .. import audit, roles, workflows

    workflow = workflows.get_visible(db, editor, workflow_id)
    roles.require_workflow(db, editor, workflow, "editor")
    row = db.scalar(select(JiraWebhook).where(JiraWebhook.workflow_id == workflow.id, JiraWebhook.node_id == node_id,
                                              JiraWebhook.environment == environment,
                                              JiraWebhook.state == "removing"))
    if row is None:
        return False
    audit.record(db, "jira_webhook.forgotten", actor=editor, target_type="workflow", target_id=workflow.id,
                 details={"step": node_id, "environment": environment, "jira_id": row.jira_id}, ip=ip)
    db.delete(row)
    return True


def signing(db: Session, box: SecretBox, workflow_id: int, node_id: str, environment: str) -> tuple[str | None, bool]:
    """(the signing secret of the step's registration, whether a call must be signed): required once a signed call
    came (Jira Cloud signs; until one is seen the address's token alone lets a call in, review of plans 69-73)."""
    row = db.scalar(select(JiraWebhook).where(
        JiraWebhook.workflow_id == workflow_id, JiraWebhook.node_id == node_id,
        JiraWebhook.environment == ("production" if environment == "production" else "uat"),
        JiraWebhook.state == "registered").limit(1))
    if row is None or not row.signing_secret:
        return None, False
    return box.decrypt(row.signing_secret), bool(row.signature_seen)


def signature_came(db: Session, workflow_id: int, node_id: str, environment: str) -> None:
    """A signed call came: from now on an unsigned one is refused."""
    db.execute(update(JiraWebhook).where(
        JiraWebhook.workflow_id == workflow_id, JiraWebhook.node_id == node_id,
        JiraWebhook.environment == ("production" if environment == "production" else "uat"),
        JiraWebhook.state == "registered", JiraWebhook.signature_seen.is_(False))
        .values(signature_seen=True).execution_options(synchronize_session=False))


class JiraHooks:
    """The thread of the server that reconciles every POLL_SECONDS."""

    def __init__(self, database: Any, box: SecretBox, public_origin: str | None, poll: float = POLL_SECONDS) -> None:
        self.database, self.box, self.public_origin, self.poll = database, box, public_origin, poll
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="flowyard-jira-hooks", daemon=True)

    def _loop(self) -> None:
        while not self.stopped.wait(self.poll):
            try:
                reconcile(self.database, box=self.box, public_origin=self.public_origin)
            except Exception:  # noqa: BLE001 - the next time tries again
                log.warning("the webhooks of Jira could not be reconciled", exc_info=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        """Ends the passes; waits for one running (its outcomes recorded before the database is closed)."""
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(TIMEOUT * 4)
