# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker threads of the server process (design of runs, B5, approach A).

Each worker takes the oldest queued run (queue.claim), runs it with the engine (engine.walk) and
writes every step as it finished, then the run's end, each in its own short transaction. One
heartbeat thread renews the leases of the runs being run, passes on a request to stop them, and
ends the runs of any process whose lease ran out (queue.recover), at the start and then every
RECOVER_EVERY. At a stop, what does not finish within the grace ends as interrupted; a worker that
finishes later writes nothing over it (queue.finish_owned)."""
from __future__ import annotations

import dataclasses
import logging
import math
import os
import secrets
import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from .. import db_pool, instance_settings
from .. import variables as project_vars
from ..custom_steps import registry
from ..db import clock, database_error_text, is_there
from ..engine import StepFailed, walk
from ..files import FileRef, FileTooLarge, RunFilesFull, row_of
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, RunFile, Workflow, utcnow
from ..projects import Invalid
from ..credentials import oauth2
from ..credentials import runtime as credentials_runtime
from ..secret_box import SecretBox
from ..nodes.respond import after_last
from . import approvals, calls, failures, file_cleaning, queue, records, run_files, upkeep
from .idle import Idle

log = logging.getLogger("flowyard.runs")

SECONDS_A_MINUTE = 60  # a run's limit in minutes, as seconds (tests make it short)
OAUTH_RECHECK = 30  # seconds: an OAuth2 credential's token read again after it, a minute before it runs out at most
RENEW_EVERY = 20.0
RECOVER_EVERY = 30.0
# A server follows Settings → Runs, and sizes the pool, every FOLLOW_EVERY (plan 75); its idle threads: runs/idle.py
FOLLOW_EVERY = 15.0
BROKE = N_("The run broke: {detail}")
FILE_NOT_KEPT = N_("The database did not take the file: {detail}")
FILES_NOT_TAKEN = N_("A file of the last run is gone or larger than this run may hold: run from the start.")
WAITED_IN_VAIN = N_("What the run waited with is gone (the encryption key was changed): run it again.")


@dataclasses.dataclass
class _Running:
    worker_id: str
    stop: threading.Event


class _Either:
    """Stopped when either is: a called run stops with the run that called it (plan 20)."""

    def __init__(self, own: threading.Event, other: Any) -> None:
        self.own, self.other = own, other

    def is_set(self) -> bool:
        return self.own.is_set() or self.other.is_set()


def _asked(ask: Callable[..., Any]) -> Callable[..., Any]:
    """`ask`, which a step calls: the database's own error, once asking again did not help, without the statement."""
    def asked(*given: Any) -> Any:
        try:
            return ask(*given)
        except SQLAlchemyError as error:
            raise StepFailed(walk.UNEXPECTED, detail=records.why(error)) from None

    return asked


@dataclasses.dataclass
class _Begun:
    """A run as its worker takes it up: what it needs of its row and of the settings, the database let go."""
    definition: dict[str, Any]
    start: str
    first: list[Any]
    stop_at: str | None
    stop_before: bool
    reused: dict[str, Any] | None
    resume: dict[str, Any] | None
    debug: bool
    about: dict[str, Any]
    limits: dict[str, Any]
    file_max: int
    files_max: int
    files_size: int


def count_for(database: Any, settings: Any) -> int:
    """How many runs at once: FLOWYARD_WORKERS when set (or a test's count), else Settings → Runs (plan 75)."""
    if settings.workers is not None:
        return settings.workers
    with database.session() as db:
        return instance_settings.run_workers(db)


class Workers:
    def __init__(self, database: Any, settings: Any, files: Any, *, count: int | None = None,
                 poll: float = 1.0) -> None:
        self.database, self.files = database, files
        self.box = SecretBox(settings.encryption_key)  # the values of credentials (plan 21)
        # fixed: by the variable or a test, never by Settings → Runs (plan 75)
        self.fixed = count is not None or settings.workers is not None
        self.count = count if count is not None else count_for(database, settings)
        # told a new count: PostgreSQL's pool follows it (Settings → Database's, or its default for the count)
        self.on_count: Callable[[int], None] = lambda count: db_pool.apply_saved(database, count)
        self.public_origin = settings.public_origin
        self.poll = poll
        self.stopped = threading.Event()
        self.idle = Idle()  # the idle threads: a few scouts, the others in reserve (plan 75)
        self.resizing = threading.Lock()  # one resize at a time, a follow's read with it (review of plans 74-75, I1)
        self.pool_count = self.count  # the count the pool was last sized for
        self.prefix = f"{socket.gethostname()[:30]}-{os.getpid()}-{secrets.token_hex(3)}"
        self.running: dict[int, _Running] = {}
        self.lock = threading.Lock()
        self.threads: list[threading.Thread] = []
        self.by_number: dict[int, threading.Thread] = {}
        self.started = False

    # -- starting and stopping -----------------------------------------------------------------
    def start(self) -> None:
        self.started = True
        if not self.count:
            return
        self._recover()
        for number in range(self.count):
            self._start_worker(number)
        self.heartbeat = threading.Thread(target=self._beat, name="flowyard-runs-heartbeat", daemon=True)
        self.heartbeat.start()

    def _start_worker(self, number: int) -> None:
        """A thread for `number` unless one holds it (one that leaves gives it up first: _keeps_going)."""
        with self.lock:
            if (held := self.by_number.get(number)) is not None and held.is_alive():
                return
            thread = threading.Thread(target=self._loop, args=(f"{self.prefix}-{number}", number),
                                      name=f"flowyard-worker-{number}", daemon=True)
            self.threads = [*(one for one in self.threads if one.is_alive()), thread]  # the ended let go (M9)
            self.by_number[number] = thread
        thread.start()

    def resize(self, count: int) -> None:
        """Runs at once now `count` (plan 75): the threads missing start at once; those past it end once idle, a
        running one after its run (never cut). One at a time (review of plans 74-75, I1)."""
        with self.resizing:
            self._resize(count)

    def _resize(self, count: int) -> None:
        with self.lock:
            self.count = count
        if self.started and not self.stopped.is_set():
            for number in range(count):
                self._start_worker(number)
        self.idle.wake_all()  # the idle ones past the count see it now
        self._size_pool()

    def _size_pool(self) -> None:
        """The pool for the count, never smaller than the threads still running a run past it (review M4)."""
        with self.lock:
            wanted = max(self.count, sum(1 for thread in self.by_number.values() if thread.is_alive()))
        if wanted != self.pool_count:
            self.pool_count = wanted
            self.on_count(wanted)

    def wake(self) -> None:
        """A run was queued: an idle worker takes it now, not at its next look (one woken; a wake while none waits is
        kept for the next that would)."""
        self.idle.wake(self.count)

    def _all_ended(self, seconds: float) -> bool:
        """Whether no run goes on any more, waited for at most `seconds`."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            with self.lock:
                if not self.running:
                    return True
            time.sleep(0.2)
        return False

    def drain(self, grace: float) -> None:
        """Maintenance (plan 48): the workers take no new run (queue.claim says none), the runs that run get `grace`
        seconds to end, those still running end as interrupted (as at a stop); the workers stay."""
        if not self._all_ended(grace):
            self._interrupt_all()
            self._all_ended(10)  # the walks asked to stop end their writes (review of plans 48 and 49, M3)

    def stop(self, grace: float = 30.0) -> None:
        """What does not finish by then ends as interrupted."""
        self.stopped.set()
        self.idle.wake_all()
        end = time.monotonic() + grace
        with self.lock:
            threads = list(self.threads)  # with those started by resize
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))
        self._interrupt_all()
        if hasattr(self, "heartbeat"):
            self.heartbeat.join(5)

    def _interrupt_all(self) -> None:
        with self.lock:
            left = dict(self.running)
        interrupted = []
        for execution_id, running in left.items():
            try:  # every interrupt first, then the walks stop: their own ends then find the runs ended (a
                # called run too, before the stop of the run that called it reaches it; review of plan 20, M1)
                with self.database.session() as db:
                    if queue.interrupt(db, execution_id, running.worker_id, utcnow()):
                        interrupted.append(execution_id)
            except Exception:  # noqa: BLE001 - the next start ends it by its lease
                log.warning("run %s could not be ended at the stop", execution_id, exc_info=True)
        for running in left.values():
            running.stop.set()
        for execution_id in interrupted:  # its action on failure waits in the queue for the next start
            self._after_error(execution_id)

    # -- the threads ---------------------------------------------------------------------------
    def _loop(self, worker_id: str, number: int) -> None:
        while self._keeps_going(number):
            try:
                with self.database.session() as db:
                    execution_id = queue.claim(db, worker_id, utcnow())
                    if execution_id is not None:  # its lease by the clock every server shares
                        queue.renew(db, execution_id, worker_id, clock(db))
                    more = execution_id is not None and queue.any_queued(db)
                self.database.away.works()
            except Exception as error:  # noqa: BLE001 - the database comes back; try again
                if not self.database.away.tells(error):
                    log.warning("taking a queued run failed", exc_info=True)
                execution_id, more = None, False
            if execution_id is None:
                self._wait_idle(number)
                continue
            if more:  # the others may sleep long (plan 75): one more looks
                self.wake()
            self.idle.promote()
            self._execute(execution_id, worker_id)

    def _keeps_going(self, number: int) -> bool:
        """Past the count (plan 75) a thread ends, never in a run, and gives its number up at once, so a resize up
        meanwhile starts it anew (review of plans 74-75, M5)."""
        with self.lock:
            if not self.stopped.is_set() and number < self.count:
                return True
            if self.by_number.get(number) is threading.current_thread():
                del self.by_number[number]
            return False

    def _wait_idle(self, number: int) -> None:
        self.idle.wait(self.poll, lambda: not self.stopped.is_set() and number < self.count)

    def _beat(self) -> None:
        renewed = recovered = followed = time.monotonic()
        while not self.stopped.wait(self.poll):
            try:  # all of it: a look that failed ended this thread, and nobody renewed a lease or heard a Stop any more
                if time.monotonic() - followed >= FOLLOW_EVERY:  # another server's save (plan 75), the pool's room
                    followed = time.monotonic()
                    self._follow()
                with self.lock:
                    running = dict(self.running)
                with self.database.session() as db:
                    for execution_id in queue.cancel_requested(db, list(running)):
                        running[execution_id].stop.set()
                    if time.monotonic() - renewed >= RENEW_EVERY:
                        renewed, now = time.monotonic(), clock(db)
                        for execution_id, one in running.items():
                            if not queue.renew(db, execution_id, one.worker_id, now):
                                one.stop.set()  # no longer its own: ended by a stop or a restart
                if time.monotonic() - recovered >= RECOVER_EVERY:
                    recovered = time.monotonic()
                    self._recover()
                self.database.away.works()
            except Exception as error:  # noqa: BLE001 - the next beat tries again
                if not self.database.away.tells(error):
                    log.warning("the heartbeat of runs failed", exc_info=True)

    def _follow(self) -> None:
        """What another server saved: the custom steps, and the count of threads, read and resized under one lock: a page's
        save meanwhile is never undone by an older read (review I1)."""
        with self.resizing:
            with self.database.session() as db:
                registry.follow(db)
                wanted = self.count if self.fixed else instance_settings.run_workers(db)
            # the threads past the count that have ended give their room back
            self._size_pool() if wanted == self.count else self._resize(wanted)

    def _recover(self) -> None:
        with self.lock:
            mine = set(self.running)
        with self.database.session() as db:
            ended = queue.recover(db, clock(db), mine)
        if ended:
            log.warning("%s runs were interrupted by a restart of the server", len(ended))
        for execution_id in ended:
            self._after_error(execution_id)

    def _replace_debug(self, execution_id: int) -> None:
        """A debug run that ended takes the place of the person's older ones of the workflow (plan 26)."""
        try:
            with self.database.session() as db:
                gone = upkeep.replace_debug(db, execution_id)
            for one in gone:
                self.files.forget(one)
        except Exception:  # noqa: BLE001 - the upkeep deletes them later
            log.warning("the older debug runs of run %s could not be deleted", execution_id, exc_info=True)

    def _after_error(self, execution_id: int) -> None:
        """A run ended as an error, in its walk or outside it (it broke, a restart or a stop
        interrupted it): the Action on failure of its start step, for a production run (plan 17;
        review of plan 13, M2)."""
        try:
            started = self.database.insist(
                lambda db: failures.start_failure_action(db, db.get(Execution, execution_id), public_origin=self.public_origin),
                kept=is_there(Execution, error_of_execution_id=execution_id))
        except Exception:  # noqa: BLE001 - the failure is recorded; its action is not run
            log.warning("the action on failure of run %s could not be queued", execution_id, exc_info=True)
            return
        if started is not None:
            self.wake()

    # -- one run -------------------------------------------------------------------------------
    def _execute(self, execution_id: int, worker_id: str, parent_stop: Any = None,
                 deadline: float | None = None, secrets: list[str] | None = None,
                 first: list[Any] | None = None) -> walk.Outcome | None:
        """Run the run this worker holds and end it; its outcome (None when it broke). A called run
        (plan 20) stops with the run that called it, and by that run's time limit too."""
        own = _Running(worker_id, threading.Event())
        with self.lock:
            self.running[execution_id] = own
        outcome = None
        secrets = [] if secrets is None else secrets  # the values of the credentials it used, never kept
        try:
            outcome = self._walk(execution_id, own.stop if parent_stop is None else _Either(own.stop, parent_stop),
                                 deadline, secrets, first)
            if outcome.status == "waiting":
                self.database.insist(lambda db: self._pause(db, execution_id, worker_id, outcome.paused, secrets))
            else:
                self._end(execution_id, worker_id, status=outcome.status, error_message=outcome.error_message,
                          error_values=records.kept_error(outcome.error_values, secrets),
                          error_node_id=outcome.error_node_id)
        except Exception as error:  # noqa: BLE001 - a run that breaks must not end its worker
            log.exception("run %s broke", execution_id)
            try:
                self._end(execution_id, worker_id, status="error", error_message=BROKE,
                          error_values=records.kept_error({"detail": records.why(error)}, secrets))
            except Exception:  # noqa: BLE001 - its lease ends it later
                log.warning("run %s could not be ended", execution_id, exc_info=True)
            outcome = None
        finally:
            with self.lock:
                if self.running.get(execution_id) is own:  # one woken as it paused may be another worker's already
                    del self.running[execution_id]
        return outcome

    def _end(self, execution_id: int, worker_id: str, **end: Any) -> None:
        """The end of a run this worker holds, and what comes after it."""
        ended = self.database.insist(
            lambda db: queue.finish_owned(db, execution_id, worker_id, now=utcnow(), **end),
            kept=lambda db, ended: ended and is_there(Execution, status=end["status"])(db, execution_id))
        if ended:
            self._replace_debug(execution_id)
            file_cleaning.after_a_run(self.database, self.files, execution_id, utcnow())
        if ended and end["status"] == "error":
            self._after_error(execution_id)

    def _pause(self, db: Any, execution_id: int, worker_id: str, paused: dict[str, Any], secrets: list[str]) -> None:
        """The run waits for an answer (plan 35): the walk's snapshot kept, no worker held; with the values it masks,
        as the resumed walk masks them too (review of plans 34-36, I1)."""
        approvals.store(db, execution_id, {**paused, "secrets": list(secrets)}, self.box)
        if queue.pause_owned(db, execution_id, worker_id, now=utcnow()):
            approvals.requeue_if_woken(db, execution_id, utcnow())
        else:  # Stop was pressed while its request went out (review of plans 34-36): it ends
            queue.finish_owned(db, execution_id, worker_id, status="canceled", now=utcnow())

    def _call(self, parent_id: int, workflow_id: Any, items: list[Any], wait: bool, stop: Any, deadline: float,
              used: list[int], file_max: int, files_max: int, secrets: list[str]) -> list[Any]:
        """Run a workflow (plan 20): the called run, its items' files copied into it; with Wait run here
        at once and what its last step gave, its files copied back; else queued."""
        with self.lock:
            worker_id = self.running[parent_id].worker_id if wait else None  # every walk here is held (_execute)

        def make(db: Any) -> tuple[int, dict[str, Any], list[Any]]:
            child, called = calls.make(db, parent_id, workflow_id, worker_id=worker_id)
            try:
                new, _size = run_files.given(db, self.files, run_files.ids_of(items), into=child.id,
                                             where=RunFile.execution_id == parent_id, file_max=file_max, left=files_max)
            except (OSError, FileTooLarge, RunFilesFull):
                self.files.forget(child.id)
                raise StepFailed(calls.CALL_FILES, **called) from None
            sent = run_files.with_files(items, new)
            # kept with the caller's values masked (review of plan 21); a waited run gets them as they are
            child.start_items = credentials_runtime.mask_items(sent, secrets)
            return child.id, called, sent

        there = is_there(Execution, parent_execution_id=parent_id)
        child_id, called, sent = self.database.insist(make, kept=lambda db, made: there(db, made[0]))
        if worker_id is None:
            self.wake()
            return []
        # one list of secrets down the chain: what the called run gives back is masked here too
        outcome = self._execute(child_id, worker_id, parent_stop=stop, deadline=deadline, secrets=secrets, first=sent)
        if outcome is not None and outcome.status == "canceled":
            raise StepFailed(calls.CALL_STOPPED, **called)
        if outcome is None or outcome.status != "success":
            raise StepFailed(calls.CALL_FAILED, run=child_id, **called)  # with its run: a link to it
        try:
            new, size = self.database.insist(lambda db: run_files.given(
                db, self.files, run_files.ids_of(outcome.last_items), into=parent_id, file_max=file_max,
                where=RunFile.execution_id == child_id, left=files_max - used[0]))
        except (OSError, FileTooLarge, RunFilesFull):
            raise StepFailed(calls.CALL_FILES, **called) from None
        used[0] += size
        return run_files.with_files(outcome.last_items, new)

    def _begin(self, db: Any, execution_id: int, given: list[Any] | None) -> _Begun | walk.Outcome:
        """The run as it starts, or goes on after it waited; an outcome when it cannot."""
        execution = db.get(Execution, execution_id)
        workflow = db.get(Workflow, execution.workflow_id)
        reused, resume = execution.reused, None  # of the last run, in a run to a step (plan 19)
        waking = approvals.waking_of(db, execution_id)  # a waiting run woken (plan 35)
        if waking is not None:
            resume = {"wake": approvals.wake_of(waking), "paused": approvals.snapshot_of(waking, self.box)}
            if not resume["paused"]:
                return walk.Outcome("error", WAITED_IN_VAIN)
            approvals.taken(db, waking.id, resume["wake"])
            reused = None  # what it took from the last run came at its first start
        file_max, files_max = instance_settings.file_max_bytes(db), instance_settings.run_files_max_bytes(db)
        size = run_files.size_of(db, execution_id)  # its files so far (a webhook's call) count in its cap
        if reused:  # with their files in this run (review of plan 19, I1), only of runs of the same workflow
            ids = run_files.ids_of(*(items for one in reused.values() for items in (one["input"], one["outputs"])))
            ours = Execution.workflow_id == workflow.id
            there = {row.id for row in run_files.held(db, ids, ours)}  # one that is deleted, the step that reads it says
            try:
                new, more = run_files.given(db, self.files, there, into=execution_id, file_max=file_max, left=files_max - size, where=ours)
            except (OSError, FileTooLarge, RunFilesFull):
                return walk.Outcome("error", FILES_NOT_TAKEN)
            size += more
            reused = {node_id: {**one, "input": run_files.with_files(one["input"], new),
                                "outputs": {name: run_files.with_files(items, new)
                                            for name, items in one["outputs"].items()}} for node_id, one in reused.items()}
        return _Begun(
            definition=execution.definition, start=execution.start_node_id,
            first=execution.start_items if given is None else given,  # a waited call's as sent (kept masked)
            stop_at=execution.stop_at, stop_before=execution.stop_before, reused=reused, resume=resume,
            debug=execution.debug,
            about={"execution_id": execution_id, "workflow_id": workflow.id, "workflow_name": workflow.name,
                   "environment": execution.environment, "started_at": execution.started_at or utcnow()},
            limits={"store_bytes": instance_settings.run_data_store_bytes(db),
                    "max_minutes": instance_settings.run_max_minutes(db),
                    "allowed_hosts": instance_settings.http_allowed_hosts(db)},
            file_max=file_max, files_max=files_max, files_size=size)

    def _walk(self, execution_id: int, stop: Any, deadline: float | None, secrets: list[str],
              given: list[Any] | None) -> walk.Outcome:
        def begun(db: Any, run: _Begun | walk.Outcome) -> bool:
            """Asked again it would find its wake taken, and begin anew; or copy the files it takes once more."""
            return isinstance(run, _Begun) and (approvals.waking_of(db, execution_id) is None if run.resume
                                                else run_files.size_of(db, execution_id) == run.files_size)

        run = self.database.insist(lambda db: self._begin(db, execution_id, given), kept=begun)
        if isinstance(run, walk.Outcome):
            return run
        hook = next((node for node in run.definition.get("nodes", []) if node.get("id") == run.start), {})
        # whose answer the call waits for: Respond to webhook's (plan 18), or the last step's
        respond_by = (hook.get("params") or {}).get("respond") if hook.get("type") == "webhookTrigger" else None
        form_run = hook.get("type") == "formTrigger"  # its sender waits for Form ending (plan 29)
        used = [run.files_size]
        answered = [False]

        def respond(answer: dict[str, Any]) -> None:
            """The first Respond to webhook of the run answers the call; the others pass their items on."""
            if answered[0]:
                return
            answered[0] = True
            kept = {name: credentials_runtime.mask(one, secrets, numbers=name == "body")  # never a value kept
                    for name, one in answer.items()}
            self.database.insist(lambda db: db.execute(
                update(Execution).where(Execution.id == execution_id, Execution.response.is_(None))
                .values(response=kept).execution_options(synchronize_session=False)))

        def save_file(stream: Any, name: str, mime: str) -> FileRef:
            """The file on the disk first, however long it comes, then its row, written as everything a run writes."""
            ref = self.files.keep(stream, execution_id=execution_id, name=credentials_runtime.mask(name, secrets),
                                  mime=mime, max_bytes=run.file_max, run_left=run.files_max - used[0])
            try:
                self.database.insist(lambda db: db.add(row_of(ref, execution_id)),
                                     kept=lambda db, _made: is_there(RunFile)(db, ref.id))
            except SQLAlchemyError as error:
                self.files.remove(execution_id, ref.id)
                raise StepFailed(FILE_NOT_KEPT, detail=database_error_text(error)) from None
            used[0] += ref.size
            return ref

        if run.resume is not None:  # the credentials' values it read before it waited (review of plans 34-36, I1)
            secrets.extend(one for one in run.resume["paused"].pop("secrets", []) if one not in secrets)

        def on_step(record: walk.StepRecord) -> None:
            fields = records.kept_step(record, secrets)
            self.database.insist(lambda db: records.add_step(db, execution_id, fields),
                                 kept=is_there(ExecutionStep, execution_id=execution_id))

        read: dict[Any, Any] = {}  # one reading of a credential for the run (not one for each item)

        tokens_at: dict[Any, float] = {}  # when an OAuth2 credential's token was last read (plan 45)

        @_asked
        def credential(credential_id: Any) -> Any:
            """Its values; nothing of the database is held while a vault or a provider is asked for them."""
            if credential_id not in read:
                read[credential_id] = self.database.insist(lambda db: credentials_runtime.of_run(
                    db, self.box, db.get(Execution, execution_id), credential_id))()
                hide(read[credential_id])
            found = read[credential_id]
            if found.kind == "oauth2" and time.monotonic() > tokens_at.get(credential_id, -math.inf) + OAUTH_RECHECK:
                found["access_token"] = oauth2.access_token(self.database, self.box, credential_id, found)
                tokens_at[credential_id] = time.monotonic()
                hide(found)
            return found

        def hide(values: Any) -> None:
            secrets.extend(one for one in credentials_runtime.secrets_of(values) if one not in secrets)

        ends = time.monotonic() + run.limits["max_minutes"] * SECONDS_A_MINUTE
        ends = ends if deadline is None else min(ends, deadline)  # a called run ends by its caller's time too

        @_asked
        def request_approval(request: dict[str, Any]) -> str:
            """A request of this run at its waiting step (plan 35); its link."""
            if not self.public_origin:
                raise StepFailed(approvals.NO_PUBLIC_URL)
            kind = request.get("kind", "approval")
            token = self.database.insist(lambda db: approvals.open(
                db, execution_id, request["node_id"], mode=request["mode"], approvers=request["approvers"],
                comment_on=request["comment_on"], valid_for=request["valid_for"], remind_after=request["remind_after"],
                now=utcnow(), title=credentials_runtime.mask(request.get("title", ""), secrets),
                text=credentials_runtime.mask(request.get("text", ""), secrets), kind=kind, form=request.get("form")),
                kept=lambda db, token: approvals.by_token(db, token) is not None)
            return approvals.link(self.public_origin, token, kind)

        @_asked
        def project_variables(action: str, given: Any) -> Any:
            """The workflow's project's variables in the run's environment (plan 36): read, or write one."""
            environment = run.about["environment"]

            def asked(db: Any) -> Any:
                found = db.get(Workflow, run.about["workflow_id"])
                person = calls.acts_for(db, db.get(Execution, execution_id))
                if person is None:
                    raise StepFailed(project_vars.ACTS_FOR_NOBODY)
                if not project_vars.open_to(db, person, found.project_id, action):
                    raise StepFailed(project_vars.NOT_THEIRS[action])
                if action == "read":
                    return project_vars.read(db, found.project_id, given, environment)
                try:
                    # whom it acts for, not who started it (code review, 13. 12.: a runner who started a version became
                    # the maker of its variable)
                    return project_vars.write(db, found, given["name"], given["value"], given["type"], environment,
                                              author_id=getattr(person, "id", None))
                except Invalid as refused:
                    raise StepFailed(refused.problems[0].message) from None

            return self.database.insist(asked)

        @_asked
        def call_workflow(workflow_id: Any, items: list[Any], wait: bool) -> list[Any]:
            return self._call(execution_id, workflow_id, items, wait, stop, ends, used, run.file_max, run.files_max,
                              secrets)

        context = walk.RunContext(
            **run.about, **run.limits, deadline=ends, cancelled=stop.is_set, save_file=save_file,
            open_file=file_cleaning.opener(self.database, self.files, execution_id),
            respond=respond if respond_by == "respond_step" or form_run else None,
            form_run=form_run, call_workflow=call_workflow, credential=credential, request_approval=request_approval,
            called_waiting=given is not None, debug=run.debug, variables=project_variables)
        outcome = walk.run(run.definition, start_node_id=run.start, first_items=run.first, context=context,
                           on_step=on_step, stop_at=run.stop_at, reuse=run.reused, stop_before=run.stop_before,
                           resume=run.resume)
        # after the last step, or a run to a step that stopped before Respond to webhook (review of plan 19)
        if outcome.status == "success" and (
                respond_by == "after_last" or (respond_by == "respond_step" and run.stop_at is not None)):
            respond(after_last(outcome.last_items))
        return outcome
