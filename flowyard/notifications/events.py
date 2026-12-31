# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the instance tells of (plan 31, Task 4; spec 2026-12-04 tasks and notifications, §4). The owner, 4. 12.: only
the instance's own troubles, which a step Notify in a workflow cannot see (a run that fails tells of it through its
own Notify): a secret store failing, sign-in through LDAP or SSO not working, the instance's mail server failing,
Email received not reading its mailbox in production (no run starts, so no Notify could), a maintenance task failing,
(plan 55, flowyard/watch.py) a disk running out of space and a slow database, and (plan 98) a step that got stuck.
Only on a change: the first failure after it worked, and
"works again" once it did not fail for a while (CALM); the state is in notification_states, changed by a conditional
UPDATE, so two processes never send one change twice and a restart sends no "works again" for nothing.

The texts are an admin's (the owner: editable, as Jellyscope's): each event's title and text for both changes, with
its variables ({store}, {error}, …); an unknown one stays as written; Reset puts the default (in the instance's
language) back. An event switched off sends nothing, but its state still follows.

A message leaves after its change is committed (record), or the change is decided apart (record_apart: a store read,
a sign-in, a task, the mail server, outside any transaction of theirs), in a thread of its own: a slow or failing
channel never delays a sign-in, a run or a task."""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, delete, event, select, update
from sqlalchemy.orm import Session

from .. import audit, instance_settings
from ..db import added
from ..i18n import translate, translate_with
from ..i18n_keys import N_
from ..models import NotificationState, Project, Workflow, utcnow
from ..projects import PERSONAL_OF, PERSONAL_OF_DELETED_USER, FieldProblem, Invalid
from ..text_keys import one_line_break
from . import channels

log = logging.getLogger("flowyard.notifications")

PARTS = ("failed_title", "failed_text", "recovered_title", "recovered_text")
MAX_TEXT = 2000
CALM = timedelta(minutes=5)
KNOWN_SECONDS = 300.0  # how long a state the database decided is taken as known (review I4)
PENDING_SECONDS = 5.0  # a state asked for and not decided yet
STOP_SECONDS = 10.0  # what still waits has at the server's stop


@dataclass(frozen=True)
class Event:
    label: str
    variables: tuple[tuple[str, str, str], ...]  # (name, what it means, an example)
    failed_title: str
    failed_text: str
    recovered_title: str
    recovered_text: str


_WORKFLOW = (("workflow", N_("The workflow's name"), "Invoices"), ("project", N_("Its project"), "Finance"))
_TIME = ("time", N_("When it happened (the instance's time zone)"), "2026-12-04 08:15")
_ERROR = ("error", N_("What went wrong"), "Connection refused")

EVENTS: dict[str, Event] = {
    "store": Event(
        N_("A secret store fails"),
        (("store", N_("The secret store's name"), "Vault of ops"), _ERROR, _TIME),
        N_("Flowyard: the secret store {store} fails"),
        N_("A run could not read from the secret store {store} at {time}: {error}"),
        N_("Flowyard: the secret store {store} works again"),
        N_("The secret store {store} answered again at {time}.")),
    "signin": Event(
        N_("Sign-in through LDAP or SSO does not work"),
        (("provider", N_("The directory or provider"), "Staff SSO"), _ERROR, _TIME),
        N_("Flowyard: sign-in through {provider} does not work"),
        N_("Sign-in through {provider} does not work since {time}: {error}"),
        N_("Flowyard: sign-in through {provider} works again"),
        N_("Sign-in through {provider} works again since {time}.")),
    "mail": Event(
        N_("The instance's mail server fails"),
        (_ERROR, _TIME),
        N_("Flowyard: the mail server fails"),
        N_("Flowyard could not send an email (an invitation, a forgotten password) at {time}: {error}"),
        N_("Flowyard: the mail server works again"),
        N_("Flowyard sent an email again at {time}.")),
    "mailbox": Event(
        N_("Email received cannot read its mailbox (production)"),
        (*_WORKFLOW, ("step", N_("The step Email received"), "Orders in"), _ERROR,
         ("link", N_("The address of the workflow"), "https://flowyard.example.com/workflows/3"), _TIME),
        N_("Flowyard: {workflow} cannot read its mailbox"),
        N_("The step {step} of {workflow} ({project}) cannot read its mailbox since {time}: {error}\n{link}"),
        N_("Flowyard: {workflow} reads its mailbox again"),
        N_("The step {step} of {workflow} ({project}) reads its mailbox again since {time}.")),
    "task": Event(
        N_("A maintenance task fails"),
        (("task", N_("The task (Settings → Tasks and backups)"), "Backup"), _ERROR, _TIME),
        N_("Flowyard: the task {task} failed"),
        N_("The task {task} failed at {time}: {error}"),
        N_("Flowyard: the task {task} works again"),
        N_("The task {task} ran without a failure again at {time}.")),
    # plan 55 (the owner, 6. 12.): looked at every minute by flowyard/watch.py
    "disk": Event(
        N_("The disk runs out of space"),
        (("folder", N_("The folder (the data folder or the backups' folder)"), "/data"),
         ("free", N_("Free space"), "1.4 GB"), ("size", N_("The disk's size"), "50.0 GB"), _TIME),
        N_("Flowyard: the disk of {folder} runs out of space"),
        N_("The disk of {folder} has {free} free of {size} ({time})."),
        N_("Flowyard: the disk of {folder} has room again"),
        N_("The disk of {folder} has {free} free of {size} again ({time}).")),
    "database": Event(
        N_("The database is slow"),
        (("seconds", N_("How long a short query took (seconds)"), "3.4"), _ERROR, _TIME),
        N_("Flowyard: the database is slow"),
        N_("A short query of the database took {seconds} s at {time}. {error}"),
        N_("Flowyard: the database answers quickly again"),
        N_("The database answers quickly again since {time}.")),
    # plan 98 (the owner, 30. 12.): one that did not stop, whose run was ended without it (runs/stuck.py)
    "stuck": Event(
        N_("A step got stuck"),
        (*_WORKFLOW, ("step", N_("The step that did not stop"), "Export"),
         ("link", N_("The address of the run"), "https://flowyard.example.com/workflows/3/runs/12"), _TIME),
        N_("Flowyard: a step of {workflow} got stuck"),
        N_("The step {step} of {workflow} ({project}) did not stop, so its run was ended without it. It holds memory until "
           "it ends by itself or the server is started again.\n{link}"),
        N_("Flowyard: the stuck step of {workflow} is gone"),
        N_("The step {step} of {workflow} ({project}) holds nothing on the server any more ({time}).")),
}

TOO_LONG = N_("At most {max} characters.")


# --- settings ------------------------------------------------------------------------------------------------------

def is_on(db: Session, name: str) -> bool:
    return instance_settings.get(db, f"notifications.event.{name}.on") != "0"


def set_on(db: Session, name: str, on: bool, *, actor: Any, ip: str | None) -> None:
    instance_settings.set(db, f"notifications.event.{name}.on", "1" if on else "0")
    audit.record(db, "notifications.event_switched", actor=actor, ip=ip, details={"event": name, "on": on})


def texts(db: Session, name: str) -> dict[str, str]:
    """The event's four texts: an admin's, or the defaults in the instance's language."""
    language = instance_settings.instance_language(db)
    return {part: instance_settings.get(db, f"notifications.text.{name}.{part}")
            or translate(getattr(EVENTS[name], part), language) for part in PARTS}


def save_texts(db: Session, name: str, values: dict[str, str], *, actor: Any, ip: str | None) -> None:
    """An admin's texts; one left empty is the default again."""
    problems = [FieldProblem(part, TOO_LONG, {"max": MAX_TEXT}) for part in PARTS if len(values.get(part) or "") > MAX_TEXT]
    if problems:
        raise Invalid(problems)
    language = instance_settings.instance_language(db)
    for part in PARTS:
        text = one_line_break(values.get(part) or "").strip()  # a browser sends "\r\n"
        # the default as the form shows it stays the default: it follows the instance's language (review M13)
        if text and text != translate(getattr(EVENTS[name], part), language):
            instance_settings.set(db, f"notifications.text.{name}.{part}", text)
        else:
            instance_settings.remove(db, f"notifications.text.{name}.{part}")
    audit.record(db, "notifications.texts_saved", actor=actor, ip=ip, details={"event": name})


def reset_texts(db: Session, name: str, *, actor: Any, ip: str | None) -> None:
    for part in PARTS:
        instance_settings.remove(db, f"notifications.text.{name}.{part}")
    audit.record(db, "notifications.texts_reset", actor=actor, ip=ip, details={"event": name})


def render(template: str, values: dict[str, Any]) -> str:
    """{name} replaced by its value once (a value's own braces stay as they are); an unknown name stays. A value makes no [text](link), of which
    Discord shows the text alone: a workflow's name could say another address. An admin's own link stays one."""
    def filled(place: re.Match[str]) -> str:
        name = place[1]
        return str(values[name]).replace("](", "]\u200b(") if name in values else place[0]

    return re.sub(r"\{(\w+)\}", filled, template)


# --- states --------------------------------------------------------------------------------------------------------

def forget(db: Session, key: str) -> None:
    """The state of a thing that is gone (a mailbox's step, a store, a provider): a new one with its key starts from
    nothing (review of plan 31, I6)."""
    db.execute(delete(NotificationState).where(NotificationState.key == key))


def changed(db: Session, key: str, failing: bool, name: str, values: dict[str, Any]) -> bool:
    """Set the state of `key`; whether it changed (never for a key seen first while it works). It works again only when
    it did not fail for CALM: one that failed now and then sent a message at every change, day and night (audit of 24.
    12. 2026). Until then what is to be said of it (the event `name` and its `values`) waits there for look_again()."""
    if db.get(NotificationState, key) is None:
        added(db, NotificationState(key=key, failing=False, changed_at=utcnow()))  # or another process did meanwhile
    now, state = utcnow(), NotificationState
    turned = and_(state.key == key, state.failing.is_not(failing), *([] if failing else [state.changed_at <= now - CALM]))
    if db.execute(update(state).where(turned).values(failing=failing, changed_at=now, waits=None)
                  .execution_options(synchronize_session=False)).rowcount:
        return True
    if failing:  # still, and when it did last
        still = update(state).where(state.key == key).values(changed_at=now, waits=None)
    else:
        still = update(state).where(state.key == key, state.failing, state.waits.is_(None)).values(
            waits=[name, {"time": _time(db), **values}])
    db.execute(still.execution_options(synchronize_session=False))
    return False


def look_again(db: Session) -> None:
    """What worked again within CALM of its last failure and did not fail since is told now (the watch, every minute):
    nobody may ask it again for days, and then neither this nor its next failure was told."""
    state = NotificationState
    for row in db.scalars(select(state).where(state.failing, state.waits.is_not(None), state.changed_at <= utcnow() - CALM)).all():
        name, values = row.waits
        record(db, name, row.key, False, values)


def record_while_there(db: Session, name: str, key: str, values: dict[str, Any]) -> None:
    """A trouble that is there as long as somebody says so, and over CALM after that (look_again): nobody may be left to
    say that it is over."""
    record(db, name, key, True, values)
    db.execute(update(NotificationState).where(NotificationState.key == key).values(
        waits=[name, {"time": _time(db), **values}]).execution_options(synchronize_session=False))


# --- sending -------------------------------------------------------------------------------------------------------

class _Sender:
    def __init__(self) -> None:
        self.jobs: queue.Queue[Any] = queue.Queue()
        self.database: Any = None
        self.box: Any = None
        self.origin = ""
        # what this process last saw the database decide, until when: a frequent read writes nothing new, and the
        # database is asked again after KNOWN_SECONDS (another process may have changed it; review I4)
        self.known: dict[str, tuple[bool, float]] = {}
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def start(self, database: Any, box: Any, origin: str | None) -> None:
        self.database, self.box, self.origin = database, box, origin or ""
        self.known = {}  # a new start knows nothing yet: the database decides
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._loop, name="flowyard-notifications", daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                if job is None:
                    return
                self._do(*job)
            except Exception:  # noqa: BLE001 - one message lost is said in the log; the next goes on
                log.warning("a notification could not be sent", exc_info=True)
            finally:
                self.jobs.task_done()

    def _do(self, name: str, key: str | None, failing: bool, values: dict[str, Any]) -> None:
        database = self.database
        if database is None:
            return
        try:
            with database.session() as db:
                decided = key is None or changed(db, key, failing, name, values)  # here (record_apart) or by the caller
                on = decided and is_on(db, name)
                if on:
                    said = texts(db, name)
                    language = instance_settings.instance_language(db)
                    values = {"time": _time(db), **values}
        except Exception:
            if key is not None:
                with self.lock:
                    self.known.pop(key, None)  # undecided: the next read asks again
            raise
        if key is not None:
            with self.lock:  # what the database decided, once committed
                self.known[key] = (failing, time.monotonic() + KNOWN_SECONDS)
        if not on:
            return
        state = "failed" if failing else "recovered"
        for name_of, value in list(values.items()):  # an English text key and its values: in the instance's language
            if isinstance(value, dict):
                values[name_of] = translate_with(value["message"], language, **value.get("values", {}))
        if values.get("path"):
            values["link"] = self.origin + values.pop("path")
        channels.send_all(database, self.box, render(said[f"{state}_title"], values),
                          render(said[f"{state}_text"], values))

    def enqueue(self, job: tuple[Any, ...]) -> bool:
        if self.thread is None or not self.thread.is_alive():
            return False  # no server here (manage.py): nothing is told
        self.jobs.put(job)
        return True


SENDER = _Sender()


def _time(db: Session) -> str:
    return utcnow().astimezone(instance_settings.time_zone(db)).strftime("%Y-%m-%d %H:%M")


def start(database: Any, box: Any, origin: str | None) -> None:
    SENDER.start(database, box, origin)


def stop() -> None:
    """At the server's stop: what waits is sent first (review M15), then the thread ends."""
    flush()
    if SENDER.thread is not None and SENDER.thread.is_alive():
        SENDER.jobs.put(None)
        SENDER.thread.join(STOP_SECONDS)
    SENDER.thread = None


def flush() -> None:
    """Wait until what was asked is sent (the tests; a stop), for STOP_SECONDS at most."""
    ends = time.monotonic() + STOP_SECONDS
    while SENDER.jobs.unfinished_tasks and time.monotonic() < ends:
        time.sleep(0.02)


def record(db: Session, name: str, key: str, failing: bool, values: dict[str, Any]) -> None:
    """A state in the caller's transaction; its message, when it changed, leaves after the commit."""
    if changed(db, key, failing, name, values):
        db.info.setdefault("flowyard_notices", []).append((name, None, failing, values))


def record_apart(name: str, key: str, failing: bool, values: dict[str, Any]) -> None:
    """A state decided in the sending thread (no transaction of the caller's; a store read is frequent: a state this
    process saw decided a while ago writes nothing)."""
    with SENDER.lock:
        known = SENDER.known.get(key)
        if known is not None and known[0] is failing and known[1] > time.monotonic():
            return
        if SENDER.enqueue((name, key, failing, values)):  # remembered for a moment while it waits its turn
            SENDER.known[key] = (failing, time.monotonic() + PENDING_SECONDS)


@event.listens_for(Session, "after_commit")
def _after_commit(db: Session) -> None:
    if db.in_nested_transaction():  # a savepoint released: the transaction is not committed yet (review M7)
        return
    for job in db.info.pop("flowyard_notices", []):
        SENDER.enqueue(job)


@event.listens_for(Session, "after_rollback")
def _after_rollback(db: Session) -> None:
    if db.in_nested_transaction():  # a savepoint rolled back: what the transaction holds besides may still commit
        return
    db.info.pop("flowyard_notices", None)


# --- what is told of -----------------------------------------------------------------------------------------------

def _names(db: Session, workflow_id: int) -> tuple[str, Any]:
    """The workflow's name and its project's."""
    workflow = db.get(Workflow, workflow_id)
    if workflow is None:
        return str(workflow_id), ""
    return workflow.name, _project_name(workflow.project)


def _project_name(project: Project) -> Any:
    """A personal project has no name of its own, and says whose it is: a text key and its values (_Sender._do)."""
    if project.kind == "team":
        return project.name
    if project.owner is None:
        return {"message": PERSONAL_OF_DELETED_USER}
    return {"message": PERSONAL_OF, "values": {"name": project.owner.name}}


def step_stuck(db: Session, workflow_id: int, run_id: int, step: str) -> None:
    """A step of the workflow, whose run was ended without it, is there still (watch.py, every minute)."""
    workflow, project = _names(db, workflow_id)
    record_while_there(db, "stuck", f"stuck:{workflow_id}", {
        "workflow": workflow, "project": project, "step": step, "path": f"/workflows/{workflow_id}/runs/{run_id}"})


def mailbox_said(db: Session, workflow_id: int, node: dict[str, Any], environment: str, problem: str | None) -> None:
    """Email received read its mailbox, or could not (runs.mailboxes), in production."""
    if environment != "production":
        return
    workflow, project = _names(db, workflow_id)
    record(db, "mailbox", f"mail:{workflow_id}:{node.get('id')}", problem is not None, {
        "workflow": workflow, "project": project, "step": node.get("name") or node.get("id"), "error": problem or "",
        "path": f"/workflows/{workflow_id}"})


def sign_in_said(provider: str, key: str, problem: str | None) -> None:
    """A directory or provider answered (None), or did not (web.login, web.auth_oidc)."""
    record_apart("signin", f"signin:{key}", problem is not None, {"provider": provider, "error": problem or ""})


def store_said(store_id: int, name: str, failed: Any) -> None:
    """A vault answered (None), or failed (a StoreFailed of its own, secrets.values)."""
    record_apart("store", f"store:{store_id}", failed is not None, {
        "store": name, **({"error": {"message": failed.message, "values": failed.values}} if failed else {})})


def mail_said(problem: str | None) -> None:
    """The instance's mail server took an e-mail (None), or did not (mail.send_prepared)."""
    record_apart("mail", "mail", problem is not None, {"error": problem or ""})
