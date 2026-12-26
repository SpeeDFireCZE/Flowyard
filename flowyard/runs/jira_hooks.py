# SPDX-License-Identifier: AGPL-3.0-or-later
"""The webhooks of Jira: event steps, registered in Jira by Flowyard (plan 70; the owner, 8. 12.: the webhook made by
Flowyard where the credential may, by hand where not).

A reconcile compares what the environments that are on want (a webhook for each Jira: event step of their version,
with its events, its JQL and the address with the step's token) with the rows of JiraWebhook (one a step and
environment), and makes them agree: a webhook missing is registered (Jira Cloud signs its calls with a secret of the
registration's own), one changed or no longer wanted is removed (a removal Jira does not take is kept and tried again;
one whose credential can no longer be read is said, to be removed by hand), a step without a credential or without the
public address, or whose credential Jira refuses the rights, is set up by hand; one Jira refuses as wrong waits for the
step to change. A step refused or set up by hand is tried again once its credential was saved. The credential is read
with the rights of who saved the version, as a run would; nothing secret is kept in a row but the signing secret,
encrypted.

Each Jira numbers its webhooks alike, so a row keeps the site and the address its webhook was registered with, and a
number is removed only where Jira's own list has it at that address (audit of 24. 12.: it took somebody else's after the
credential named another Jira). A webhook at another address of a Flowyard, or in a Jira the credential no longer names,
stays, and the step says so: it may be the one a copy of this Flowyard still uses.

The review of plans 69-73: a pass first decides in one short transaction what each row needs; before each call of Jira
it claims the row (a conditional UPDATE of `claimed_until`, so two servers never work on the same step), calls Jira
outside any transaction (a slow Jira never holds the database: SQLite's lock) and writes the outcome in a short one. A
step that changed meanwhile is put right by the next pass. Before a registration it removes the webhooks Jira already
has at the step's address (one an earlier pass made but never heard back of), so a lost answer never makes a second
webhook. It runs in a thread of the server every POLL_SECONDS, never in a request: Jira may be slow."""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from .. import audit, authors, i18n, instance_settings, maintenance, workflows
from ..credentials import runtime
from ..db import added
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, JiraWebhook, User, Workflow, WorkflowVersion, utcnow
from ..nodes.services import jira_api, jira_trigger
from ..secret_box import SecretBox
from . import webhook_tokens
from .start import Start, starts_on

log = logging.getLogger("flowyard.runs")

POLL_SECONDS = 30.0
TIMEOUT = 10.0
CLAIM = timedelta(seconds=120)  # longer than a step's calls: the webhooks at its address, removals, the registration
NO_PUBLIC_ADDRESS = N_("Flowyard has no public address (FLOWYARD_PUBLIC_URL), so Jira cannot call it.")
NO_CREDENTIAL = N_("Choose a Jira credential of an administrator for Flowyard to register the webhook, or set it up "
                   "by hand.")
NO_EVENTS = N_("Tick at least one event for Jira to call.")
NAME = "Flowyard: "  # a webhook's in Jira, before its workflow's
HOOK = "webhook"  # /webhook/ or /webhook-uat/ in the address of one of a Flowyard's
LEFT_IN_JIRA = N_("Flowyard cannot read the credential to remove webhook {jira_id} from Jira: remove it there by hand, "
                  "then choose Forget.")
LEFT_ELSEWHERE = N_("Webhook {jira_id} at {address} stays in Jira ({site}): remove it there by hand if no other Flowyard "
                    "uses it.")
UNFINISHED = N_("Flowyard could not finish it; it tries again.")
# The credential cannot be read: gone, or no longer one this workflow may use
UNREADABLE = (runtime.NOT_THERE, runtime.NOT_FOR_THIS_WORKFLOW)


class _Want:
    """What one step of one environment wants registered."""

    def __init__(self, start: Start, name: str, user_id: int | None, address: str | None, token: str) -> None:
        params = start.node.get("params") or {}
        self.workflow_id, self.name, self.environment = start.workflow_id, name, start.environment
        self.node_id, self.user_id = start.node["id"], user_id
        self.credential_id = (start.node.get("credentials") or {}).get("jira")
        self.events = [one.strip() for one in str(params.get("events") or "").split(",")
                       if one.strip() in jira_trigger.EVENTS]
        self.jql = str(params.get("jql") or "").strip()
        self.address, self.url = address, f"{address}?token={token}" if address else None
        self.fingerprint = hashlib.sha256(json.dumps(
            [self.events, self.jql, self.url, self.credential_id], sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class _Job:
    """A call of Jira a row needs: its registration (`want`) or its removal, and the registration it has now."""

    row_id: int
    fingerprint: str
    credential_id: Any
    user_id: Any
    environment: str
    workflow_id: int | None
    jira_id: str | None
    site: str | None
    address: str | None
    problem: dict[str, Any] | None
    want: _Want | None = None


def _address(public_origin: str | None, environment: str, path: str) -> str | None:
    prefix = "webhook" if environment == "production" else "webhook-uat"
    return f"{public_origin}/{prefix}/{path.strip().strip('/')}" if public_origin else None


def _wanted(db: Session, box: SecretBox, public_origin: str | None) -> dict[tuple[int, str, str], _Want]:
    found: dict[tuple[int, str, str], _Want] = {}
    for start in starts_on(db, "jiraTrigger"):
        path = str((start.node.get("params") or {}).get("path") or "")
        if not path.strip():
            continue
        try:
            token = webhook_tokens.token_for(db, box, start.workflow_id, start.node["id"], start.environment)
        except Exception:  # noqa: BLE001 - this one waits; the others are reconciled
            log.warning("the token of Jira step %s of workflow %s could not be made", start.node["id"], start.workflow_id,
                        exc_info=True)
            continue
        found[(start.workflow_id, start.node["id"], start.environment)] = _Want(
            start, db.scalar(select(Workflow.name).where(Workflow.id == start.workflow_id)) or "",
            db.scalar(select(WorkflowVersion.saved_by).where(WorkflowVersion.id == start.version_id)),
            _address(public_origin, start.environment, path), token)
    return found


def _api(database: Any, job: _Job, box: SecretBox) -> jira_api.JiraApi:
    """Jira with the job's credential, read before it is called: the transaction ends before a vault is asked."""
    with database.session() as db:
        read, allowed = _reader(db, job, box), instance_settings.http_allowed_hosts(db)
    # the guard's own list (the internal hosts the administrator allowed), as a run's calls: never the credential's
    # host, which would let a credential name any internal address (review of plans 69-73, critical 1)
    return jira_api.JiraApi(read(), seconds=lambda: TIMEOUT, allowed=allowed)


def _reader(db: Session, job: _Job, box: SecretBox) -> Any:
    person: Any = db.get(User, job.user_id) if isinstance(job.user_id, int) else None
    workflow = db.get(Workflow, job.workflow_id) if person is None and job.workflow_id is not None else None
    if workflow is not None:  # the author deleted since: the project, in the role kept (plan 82)
        person = authors.of_version(db, workflow, workflow.production_version if job.environment == "production"
                                    else workflow.uat_version)
    return runtime.reader(db, box, person, job.environment, job.credential_id, job.workflow_id, for_run=True)


def _said(message: str, **values: Any) -> dict[str, Any]:
    return {"message": message, "values": {key: str(value)[:300] for key, value in values.items()}}


def _fresh(row: JiraWebhook, want: _Want) -> None:
    """The row made to register what the step wants now: nothing of an earlier registration kept."""
    row.credential_id, row.user_id, row.fingerprint = want.credential_id, want.user_id, want.fingerprint
    row.jira_id, row.site, row.address, row.signing_secret, row.signature_seen = None, None, None, None, False
    row.state, row.problem = "pending", None
    if want.address is None:
        row.state, row.problem = "manual", _said(NO_PUBLIC_ADDRESS)
    elif want.credential_id is None:
        row.state, row.problem = "manual", _said(NO_CREDENTIAL)
    elif not want.events:
        row.state, row.problem = "refused", _said(NO_EVENTS)


def _job(row: JiraWebhook, want: _Want | None = None) -> _Job:
    return _Job(row.id, row.fingerprint, row.credential_id, row.user_id, row.environment, row.workflow_id, row.jira_id,
                row.site, row.address, row.problem, want)


def _plan(db: Session, box: SecretBox, public_origin: str | None) -> list[_Job]:
    """What each row needs, but those another server works on; no call of Jira."""
    now = utcnow()
    wanted = _wanted(db, box, public_origin)
    jobs: list[_Job] = []
    rows = {(row.workflow_id, row.node_id, row.environment): row for row in db.scalars(select(JiraWebhook))}
    saved: dict[int, datetime] = dict(db.execute(select(Credential.id, Credential.updated_at).where(
        Credential.id.in_({row.credential_id for row in rows.values()}))).all())
    for key, row in rows.items():
        want = wanted.get(key)  # type: ignore[arg-type]
        if row.claimed_until is not None and row.claimed_until >= now:
            continue
        if row.state == "removing" or want is None or want.fingerprint != row.fingerprint:
            if row.jira_id is not None:  # in Jira: removed first
                if row.state != "removing":
                    row.state, row.problem = "removing", None
                jobs.append(_job(row))
                continue
            if want is None:
                db.delete(row)
                continue
            left = row.problem if (row.problem or {}).get("message") == LEFT_ELSEWHERE else None
            _fresh(row, want)
            row.problem = row.problem or left
        elif want.user_id != row.user_id and want.user_id is not None:
            row.user_id = want.user_id  # who saved the newest version reads the credential (the same: fingerprint)
        renewed = row.credential_id in saved and saved[row.credential_id] > row.updated_at
        if row.state == "pending" or renewed and want.events and want.address:  # another Jira behind it, or new rights
            jobs.append(_job(row, want))
    for key in wanted.keys() - rows.keys():
        row = JiraWebhook(workflow_id=key[0], node_id=key[1], environment=key[2])
        _fresh(row, wanted[key])
        if added(db, row) and row.state == "pending":  # else another server made it meanwhile: its own
            jobs.append(_job(row, wanted[key]))
    db.flush()
    return jobs


def _claimed(database: Any, job: _Job) -> bool:
    """Whether this server takes the row for CLAIM: no other server holds it, and it is as the pass saw it."""
    with database.session() as db:
        return bool(db.execute(update(JiraWebhook).where(
            JiraWebhook.id == job.row_id, JiraWebhook.fingerprint == job.fingerprint, JiraWebhook.jira_id == job.jira_id,
            or_(JiraWebhook.claimed_until.is_(None), JiraWebhook.claimed_until < utcnow()))
            .values(claimed_until=utcnow() + CLAIM).execution_options(synchronize_session=False)).rowcount)


def _register(api: jira_api.JiraApi, job: _Job, box: SecretBox) -> dict[str, Any]:
    """Register the step's webhook in Jira; what the row records of it."""
    want, left = job.want, job.problem if (job.problem or {}).get("message") == LEFT_ELSEWHERE else None
    if job.jira_id is not None and job.site in (None, api.base):  # only the credential was saved: it is where it was
        return {"site": api.base}
    if job.jira_id is not None:  # the credential names another Jira since
        left = _stays(job, job.address, job.site)
    for stray in api.webhooks_at(want.url):  # an earlier pass's, whose answer was lost: never a second one
        api.remove_webhook(stray)
    secret = secrets.token_urlsafe(32)
    jira_id = api.register_webhook(f"{NAME}{want.name}"[:200], want.url, want.events, want.jql, secret)
    return {"state": "registered", "jira_id": jira_id, "site": api.base, "address": want.address, "problem": left,
            "signing_secret": box.encrypt(secret) if api.cloud else None, "signature_seen": False}


def _remove(api: jira_api.JiraApi, job: _Job, public_origin: str | None) -> dict[str, Any] | None:
    """Remove the row's webhook from Jira, when it is still ours to remove; what the row records (None: it goes)."""
    if job.site is not None and job.site != api.base:  # it is in the Jira the credential named before
        return _left(job, job.address, job.site)
    address = (api.webhooks().get(job.jira_id) or "").partition("?")[0]
    if not address:  # gone already
        return None
    parts = urlsplit(address)
    if job.address is not None and address != job.address or f"/{HOOK}" not in parts.path:
        return None  # somebody else's, by the number ours had
    if f"{parts.scheme}://{parts.netloc}" != public_origin:
        return _left(job, address, api.base)
    api.remove_webhook(job.jira_id)
    return None


def _left(job: _Job, address: str | None, site: str) -> dict[str, Any]:
    return {"state": "pending", "jira_id": None, "fingerprint": "", "problem": _stays(job, address, site)}


def _stays(job: _Job, address: str | None, site: str) -> dict[str, Any]:
    """Said in the log too: while the address of before still comes here, each event starts the workflow twice."""
    log.warning("webhook %s at %s stays in Jira (%s): remove it there by hand if no other Flowyard uses it", job.jira_id, address, site)
    return _said(LEFT_ELSEWHERE, jira_id=job.jira_id, address=address, site=site)


def _outcome(job: _Job, box: SecretBox, database: Any, public_origin: str | None) -> dict[str, Any] | None:
    """Call Jira for the job, outside any transaction; what to record (None: the row goes)."""
    removing = job.want is None
    try:
        api = _api(database, job, box)
        return _remove(api, job, public_origin) if removing else _register(api, job, box)
    except StepFailed as failed:
        status, problem = failed.values.get("status"), _said(failed.message, **failed.values)
        if removing:
            if status == 404:  # gone from Jira already
                return None
            if failed.message in UNREADABLE:  # nobody can remove it now: said, kept until forgotten
                problem = _said(LEFT_IN_JIRA, jira_id=job.jira_id)
            return {"state": "removing", "problem": problem}
        if status in (401, 403) or failed.message in UNREADABLE:
            return {"state": "manual", "problem": problem}
        # Jira says it is wrong: waits for the step to change; not when it says "too many at once" or "too slow"
        if isinstance(status, int) and 400 <= status < 500 and status not in (408, 425, 429):
            return {"state": "refused", "problem": problem}
        return {"state": "pending", "problem": problem}
    except Exception:  # noqa: BLE001 - this step waits for the next pass; the others go on
        log.warning("the webhook in Jira of step %s could not be %s", job.row_id,
                    "removed" if removing else "registered", exc_info=True)
        return {"state": "removing" if removing else "pending", "problem": _said(UNFINISHED)}


def _record(database: Any, job: _Job, outcome: dict[str, Any] | None) -> None:
    with database.session() as db:
        row = db.get(JiraWebhook, job.row_id)
        if row is None:
            return
        if outcome is None:
            db.delete(row)
            return
        changed = row.fingerprint != job.fingerprint  # the step was saved while Jira was called
        for name, value in outcome.items():
            setattr(row, name, value)
        if changed and row.jira_id is not None:
            row.state = "removing"  # what was registered is of before: the next pass puts it right
        row.claimed_until, row.updated_at = None, utcnow()


def reconcile(database: Any, *, box: SecretBox, public_origin: str | None) -> None:
    """Make the webhooks in Jira what the environments that are on want (the module's docstring). `database`: what
    gives sessions (flowyard.db.Database)."""
    for _round in range(2):  # what takes the place of a webhook removed is registered at once
        if maintenance.on():  # the database moves (plan 48)
            return
        with database.session() as db:
            jobs = _plan(db, box, public_origin)
        removed = False
        for job in jobs:
            if _claimed(database, job):
                _record(database, job, _outcome(job, box, database, public_origin))
                removed = removed or job.want is None
        if not removed:
            return


def _version_holds(workflow: Workflow, environment: str, node_id: str) -> bool:
    version = workflow.production_version if environment == "production" else workflow.uat_version
    return version is not None and any(node.get("id") == node_id and node.get("type") == "jiraTrigger"
                                       for node in version.definition.get("nodes", []))


def states(db: Session, viewer: Any, workflow_id: int, node_id: str) -> dict[str, dict[str, Any]]:
    """The step's webhook in each environment, for its window (plan 70): off (the environment is), unsaved (on, but its
    version does not hold this step yet), waiting (not reconciled yet), registered, manual, refused, pending or
    removing, with Jira's last refusal in the reader's words. NotFound for one who does not see the workflow."""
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
    workflow = workflows.get_as(db, editor, workflow_id, "editor")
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
        JiraWebhook.environment == ("production" if environment == "production" else "uat")))
    if row is None or not row.signing_secret:  # one being removed keeps its own until it is (audit of 24. 12.)
        return None, False
    return box.decrypt(row.signing_secret), bool(row.signature_seen)


def signature_came(db: Session, workflow_id: int, node_id: str, environment: str) -> None:
    """A signed call came: from now on an unsigned one is refused."""
    db.execute(update(JiraWebhook).where(
        JiraWebhook.workflow_id == workflow_id, JiraWebhook.node_id == node_id,
        JiraWebhook.environment == ("production" if environment == "production" else "uat"),
        JiraWebhook.signature_seen.is_(False))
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
            except Exception as error:  # noqa: BLE001 - the next time tries again
                if not self.database.away.tells(error):
                    log.warning("the webhooks of Jira could not be reconciled", exc_info=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        """Ends the passes; waits for one running (its outcomes recorded before the database is closed)."""
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(TIMEOUT * 4)
