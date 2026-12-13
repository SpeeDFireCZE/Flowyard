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
import os
import secrets
import socket
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

from sqlalchemy import func, select, update

from .. import db_pool, instance_settings
from .. import variables as project_vars
from ..engine import StepFailed, walk
from ..files import FileRef, FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..models import Execution, RunFile, Workflow, utcnow
from ..projects import Invalid
from ..credentials import runtime as credentials_runtime
from ..secret_box import SecretBox
from . import approvals, calls, failures, queue, records, upkeep
from .idle import Idle

log = logging.getLogger("flowyard.runs")

SECONDS_A_MINUTE = 60  # a run's limit in minutes, as seconds (tests make it short)
OAUTH_RECHECK = 30  # seconds: an OAuth2 credential's token read again after it, a minute before it runs out at most
RENEW_EVERY = 20.0
RECOVER_EVERY = 30.0
# A server follows Settings → Runs, and sizes the pool, every FOLLOW_EVERY (plan 75); its idle threads: runs/idle.py
FOLLOW_EVERY = 15.0
BROKE = N_("The run broke: {detail}")
FILES_NOT_TAKEN = N_("A file of the last run is gone or larger than this run may hold: run from the start.")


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


def _ref_ids(value: Any) -> set[str]:
    """The ids of the files the items in `value` carry, wherever they are in it."""
    found: set[str] = set()
    if isinstance(value, list):
        for one in value:
            found |= _ref_ids(one)
    elif isinstance(value, dict):
        if isinstance(value.get("binary"), dict):
            found |= {ref["id"] for ref in value["binary"].values() if isinstance(ref, dict) and isinstance(ref.get("id"), str)}
        for key, one in value.items():
            if key != "binary":
                found |= _ref_ids(one)
    return found


def _files_size(db: Any, execution_id: int) -> int:
    """The bytes of the run's files so far."""
    return int(db.scalar(select(func.coalesce(func.sum(RunFile.size), 0))
                         .where(RunFile.execution_id == execution_id)) or 0)


def _moved(value: Any, copies: dict[str, dict[str, Any]]) -> Any:
    """`value` with the references of the files in `copies` swapped for their copies."""
    if isinstance(value, list):
        return [_moved(one, copies) for one in value]
    if isinstance(value, dict):
        made = {key: _moved(one, copies) for key, one in value.items() if key != "binary"}
        if "binary" in value:
            made["binary"] = ({name: copies.get(ref.get("id"), ref) if isinstance(ref, dict) else ref
                               for name, ref in value["binary"].items()} if isinstance(value["binary"], dict)
                              else value["binary"])
        return {key: made[key] for key in value}
    return value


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
        self.box = SecretBox([settings.encryption_key])  # the values of credentials (plan 21)
        # fixed: by the variable or a test, never by Settings → Runs (plan 75)
        self.fixed = count is not None or settings.workers is not None
        self.count = count if count is not None else count_for(database, settings)
        # told a new count: PostgreSQL's pool follows it (Settings → Database's, or its default for the count)
        self.on_count: Callable[[int], None] = lambda count: db_pool.apply_saved(database, count)
        self.public_origin = getattr(settings, "public_origin", None)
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

    def drain(self, grace: float = 120.0) -> int:
        """Maintenance (plan 48): the workers take no new run (queue.claim says none), the runs that run get `grace`
        seconds to end, those still running are interrupted (queued again, as at a stop); the workers stay. How many
        were interrupted."""
        end = time.monotonic() + grace
        while time.monotonic() < end:
            with self.lock:
                if not self.running:
                    return 0
            time.sleep(0.2)
        interrupted = self._interrupt_all()
        settle = time.monotonic() + 10  # the walks asked to stop end their writes (review of plans 48 and 49, M3)
        while time.monotonic() < settle:
            with self.lock:
                if not self.running:
                    break
            time.sleep(0.2)
        return interrupted

    def stop(self, grace: float = 30.0) -> None:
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

    def _interrupt_all(self) -> int:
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
        for execution_id in interrupted:  # queued now, run at the next start
            self._after_error(execution_id)
        return len(interrupted)

    # -- the threads ---------------------------------------------------------------------------
    def _loop(self, worker_id: str, number: int) -> None:
        while self._keeps_going(number):
            try:
                with self.database.session() as db:
                    execution_id = queue.claim(db, worker_id, utcnow())
                    more = execution_id is not None and queue.any_queued(db)
            except Exception:  # noqa: BLE001 - the database comes back; try again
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
            if time.monotonic() - followed >= FOLLOW_EVERY:  # another server's save (plan 75), the pool's room
                followed = time.monotonic()
                self._follow()
            with self.lock:
                running = dict(self.running)
            try:
                with self.database.session() as db:
                    for execution_id in queue.cancel_requested(db, list(running)):
                        running[execution_id].stop.set()
                    if time.monotonic() - renewed >= RENEW_EVERY:
                        renewed = time.monotonic()
                        for execution_id, one in running.items():
                            if not queue.renew(db, execution_id, one.worker_id, utcnow()):
                                one.stop.set()  # no longer its own: ended by a stop or a restart
                if time.monotonic() - recovered >= RECOVER_EVERY:
                    recovered = time.monotonic()
                    self._recover()
            except Exception:  # noqa: BLE001 - the next beat tries again
                log.warning("the heartbeat of runs failed", exc_info=True)

    def _follow(self) -> None:
        """Read and resized under one lock: a page's save meanwhile is never undone by an older read (review I1)."""
        with self.resizing:
            if not self.fixed:
                try:
                    with self.database.session() as db:
                        wanted = instance_settings.run_workers(db)
                except Exception:  # noqa: BLE001 - the next beat reads it again
                    log.warning("Settings → Runs could not be read", exc_info=True)
                    wanted = self.count
                if wanted != self.count:
                    self._resize(wanted)
                    return
            self._size_pool()  # the threads past the count that have ended give their room back

    def _recover(self) -> None:
        with self.database.session() as db:
            ended = queue.recover(db, utcnow())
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
                if self.files is not None:
                    self.files.forget(one)
        except Exception:  # noqa: BLE001 - the upkeep deletes them later
            log.warning("the older debug runs of run %s could not be deleted", execution_id, exc_info=True)

    def _after_error(self, execution_id: int) -> None:
        """A run ended as an error, in its walk or outside it (it broke, a restart or a stop
        interrupted it): the Action on failure of its start step, for a production run (plan 17;
        review of plan 13, M2)."""
        try:
            with self.database.session() as db:
                started = failures.start_failure_action(db, db.get(Execution, execution_id),
                                                        public_origin=self.public_origin)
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
        stop = threading.Event()
        with self.lock:
            self.running[execution_id] = _Running(worker_id, stop)
        outcome = None
        secrets = [] if secrets is None else secrets  # the values of the credentials it used, never kept
        try:
            outcome = self._walk(execution_id, stop if parent_stop is None else _Either(stop, parent_stop), deadline,
                                 secrets, first)
            if outcome.status == "waiting":  # for an answer (plan 35): the walk's snapshot kept, no worker held
                with self.database.session() as db:
                    # with the values it masks: the resumed walk masks them too (review of plans 34-36, I1)
                    approvals.store(db, execution_id, {**outcome.paused, "secrets": list(secrets)}, self.box)
                    if queue.pause_owned(db, execution_id, worker_id, now=utcnow()):
                        approvals.requeue_if_woken(db, execution_id, utcnow())
                    else:  # Stop was pressed while its request went out (review of plans 34-36): it ends
                        queue.finish_owned(db, execution_id, worker_id, status="canceled", now=utcnow())
                return outcome
            with self.database.session() as db:
                ended = queue.finish_owned(db, execution_id, worker_id, status=outcome.status, now=utcnow(),
                                           error_message=outcome.error_message,
                                           error_values=credentials_runtime.mask(outcome.error_values, secrets),
                                           error_node_id=outcome.error_node_id)
            if ended:
                self._replace_debug(execution_id)
            if ended and outcome.status == "error":
                self._after_error(execution_id)
        except Exception as error:  # noqa: BLE001 - a run that breaks must not end its worker
            log.exception("run %s broke", execution_id)
            detail = credentials_runtime.mask("".join(traceback.format_exception_only(type(error), error)).strip()[:500],
                                              secrets)
            try:
                with self.database.session() as db:
                    ended = queue.finish_owned(db, execution_id, worker_id, status="error", now=utcnow(),
                                               error_message=BROKE, error_values={"detail": detail})
                if ended:
                    self._replace_debug(execution_id)
                    self._after_error(execution_id)
            except Exception:  # noqa: BLE001 - its lease ends it later
                log.warning("run %s could not be ended", execution_id, exc_info=True)
            outcome = None
        finally:
            with self.lock:
                self.running.pop(execution_id, None)
        return outcome

    def _copy_files(self, db: Any, into_id: int, where: Any, data: Any, file_max: int, files_max: int,
                    used: int) -> tuple[Any, int]:
        """`data` with copies, in the run `into_id`, of the files its items carry, taken from the runs
        `where` allows; and their bytes. FileNotFoundError, FileTooLarge or RunFilesFull when one cannot
        come (a file belongs to its run: its folder, its page's links, its upkeep)."""
        wanted = _ref_ids(data)
        if not wanted:
            return data, 0
        copies: dict[str, dict[str, Any]] = {}
        size = 0
        for row in db.scalars(select(RunFile).join(Execution, Execution.id == RunFile.execution_id)
                              .where(RunFile.id.in_(sorted(wanted)), where)):
            with self.files.open(row.execution_id, row.id) as opened:
                ref = self.files.put(db, opened, execution_id=into_id, name=row.name, mime=row.mime,
                                     max_bytes=file_max, run_left=files_max - used - size)
            size += ref.size
            copies[row.id] = ref.to_json()
        if set(copies) != wanted:
            raise FileNotFoundError("a file to copy")
        return _moved(data, copies), size

    def _call(self, parent_id: int, workflow_id: Any, items: list[Any], wait: bool, stop: Any, deadline: float,
              used: list[int], file_max: int, files_max: int, secrets: list[str]) -> list[Any]:
        """Run a workflow (plan 20): the called run, its items' files copied into it; with Wait run here
        at once and what its last step gave, its files copied back; else queued."""
        with self.lock:
            holder = self.running.get(parent_id)
        if holder is None:  # every walk of this worker is held (_execute): never, but never queued unawares
            raise StepFailed(calls.NOT_HELD)
        worker_id = holder.worker_id if wait else None
        with self.database.session() as db:
            child, name = calls.make(db, parent_id, workflow_id, worker_id=worker_id)
            try:
                sent, _size = self._copy_files(db, child.id, RunFile.execution_id == parent_id, items, file_max,
                                               files_max, 0)
                # kept with the caller's values masked (review of plan 21); a waited run gets them as they are
                child.start_items = credentials_runtime.mask(sent, secrets)
            except (OSError, FileTooLarge, RunFilesFull):
                self.files.forget(child.id)
                raise StepFailed(calls.CALL_FILES, name=name) from None
            child_id = child.id
        if worker_id is None:
            self.wake()
            return []
        # one list of secrets down the chain: what the called run gives back is masked here too
        outcome = self._execute(child_id, worker_id, parent_stop=stop, deadline=deadline, secrets=secrets, first=sent)
        if outcome is not None and outcome.status == "canceled":
            raise StepFailed(calls.CALL_STOPPED, name=name)
        if outcome is None or outcome.status != "success":
            raise StepFailed(calls.CALL_FAILED, name=name, run=child_id, workflow=workflow_id)  # a link to it
        try:
            with self.database.session() as db:
                back, size = self._copy_files(db, parent_id, RunFile.execution_id == child_id, outcome.last_items,
                                              file_max, files_max, used[0])
        except (OSError, FileTooLarge, RunFilesFull):
            raise StepFailed(calls.CALL_FILES, name=name) from None
        used[0] += size
        return back

    def _carry_files(self, db: Any, execution_id: int, workflow_id: int, reused: dict[str, Any], file_max: int,
                     files_max: int) -> dict[str, Any]:
        """The data taken from the last run with copies of their files in this run (review of plan 19, I1),
        only of runs of the same workflow."""
        return self._copy_files(db, execution_id, Execution.workflow_id == workflow_id, reused, file_max, files_max,
                                _files_size(db, execution_id))[0]

    def _walk(self, execution_id: int, stop: Any, deadline: float | None = None,
              secrets: list[str] | None = None, given: list[Any] | None = None) -> walk.Outcome:
        with self.database.session() as db:
            execution = db.get(Execution, execution_id)
            workflow = db.get(Workflow, execution.workflow_id)
            definition, start, first = execution.definition, execution.start_node_id, execution.start_items
            first = first if given is None else given  # a waited call's items as sent (kept masked)
            stop_at, reused = execution.stop_at, execution.reused  # a run to a step (plan 19)
            stop_before = execution.stop_before  # up to it, without it (plan 26)
            debug, environment = execution.debug, execution.environment
            waking = approvals.waking_of(db, execution_id)  # a waiting run woken (plan 35)
            resume = None
            if waking is not None:
                resume = {"paused": approvals.snapshot_of(waking, self.box), "wake": approvals.wake_of(waking)}
                approvals.taken(db, waking.id)
                reused = None  # what it took from the last run came at its first start
            limits = {"store_bytes": instance_settings.run_data_store_bytes(db),
                      "max_minutes": instance_settings.run_max_minutes(db),
                      "allowed_hosts": instance_settings.http_allowed_hosts(db)}
            file_max, files_max = instance_settings.file_max_bytes(db), instance_settings.run_files_max_bytes(db)
            context_of = {"execution_id": execution_id, "workflow_id": workflow.id, "workflow_name": workflow.name,
                          "environment": execution.environment, "started_at": execution.started_at or utcnow()}
            if reused:
                try:
                    reused = self._carry_files(db, execution_id, workflow.id, reused, file_max, files_max)
                except (OSError, FileTooLarge, RunFilesFull):
                    return walk.Outcome("error", FILES_NOT_TAKEN)
            # the run's files so far (a webhook's call, the copies above) count in its cap
            already = _files_size(db, execution_id)
            hook = next((node for node in definition.get("nodes", []) if node.get("id") == start), {})
            # a call waits for the answer of Respond to webhook (plan 18)
            answers = hook.get("type") == "webhookTrigger" and (hook.get("params") or {}).get("respond") == "respond_step"
            form_run = hook.get("type") == "formTrigger"  # its sender waits for Form ending (plan 29)
        used = [already]
        answered = [False]

        def respond(answer: dict[str, Any]) -> None:
            """The first Respond to webhook of the run answers the call; the others pass their items on."""
            if answered[0]:
                return
            answered[0] = True
            with self.database.session() as db:
                db.execute(update(Execution).where(Execution.id == execution_id, Execution.response.is_(None))
                           .values(response=credentials_runtime.mask(answer, secrets))  # never a value kept
                           .execution_options(synchronize_session=False))

        def save_file(stream: Any, name: str, mime: str) -> FileRef:
            with self.database.session() as db:
                ref = self.files.put(db, stream, execution_id=execution_id, name=name, mime=mime, max_bytes=file_max,
                                     run_left=files_max - used[0])
            used[0] += ref.size
            return ref

        secrets = [] if secrets is None else secrets
        if resume is not None:  # the credentials' values it read before it waited (review of plans 34-36, I1)
            secrets.extend(one for one in resume["paused"].pop("secrets", []) if one not in secrets)

        def on_step(record: walk.StepRecord) -> None:
            with self.database.session() as db:  # never a credential's value in what the run keeps (plan 21)
                records.add_step(db, execution_id, credentials_runtime.mask(dataclasses.asdict(record), secrets))

        read: dict[Any, Any] = {}  # one reading of a credential for the run (not one for each item)

        tokens_at: dict[Any, float] = {}  # when an OAuth2 credential's token was last read (plan 45)

        def credential(credential_id: Any) -> Any:
            fresh = credential_id not in read
            if fresh or (read[credential_id].kind == "oauth2"
                         and time.monotonic() - tokens_at.get(credential_id, 0) > OAUTH_RECHECK):
                with self.database.session() as db:
                    if fresh:
                        read[credential_id] = credentials_runtime.resolve(db, self.box, db.get(Execution, execution_id),
                                                                           credential_id)
                    if read[credential_id].kind == "oauth2":  # its access token, renewed when it runs out; a long run
                        from ..credentials import oauth2  # reads it again (review of the night, minor)
                        from ..models import Credential

                        found = read[credential_id]
                        found["access_token"] = oauth2.access_token(db, self.box, db.get(Credential, credential_id),
                                                                    found, found.environment)
                        tokens_at[credential_id] = time.monotonic()
                secrets.extend(one for one in credentials_runtime.secrets_of(read[credential_id]) if one not in secrets)
            return read[credential_id]

        ends = time.monotonic() + limits["max_minutes"] * SECONDS_A_MINUTE
        ends = ends if deadline is None else min(ends, deadline)  # a called run ends by its caller's time too

        def request_approval(request: dict[str, Any]) -> str:
            """A request of this run at its waiting step (plan 35); its link."""
            if not self.public_origin:
                raise StepFailed(approvals.NO_PUBLIC_URL)
            kind = request.get("kind", "approval")
            with self.database.session() as db:
                token = approvals.open(db, execution_id, request["node_id"], mode=request["mode"],
                                       approvers=request["approvers"], comment_on=request["comment_on"],
                                       valid_for=request["valid_for"], remind_after=request["remind_after"],
                                       now=utcnow(), title=credentials_runtime.mask(request.get("title", ""), secrets),
                                       text=credentials_runtime.mask(request.get("text", ""), secrets),
                                       kind=kind, form=request.get("form"))
            return approvals.link(self.public_origin, token, kind)

        def project_variables(action: str, given: Any) -> Any:
            """The workflow's project's variables in the run's environment (plan 36): read, or write one."""
            with self.database.session() as db:
                found = db.get(Workflow, context_of["workflow_id"])
                person = calls.acts_for(db, db.get(Execution, execution_id))
                if person is None:
                    raise StepFailed(project_vars.ACTS_FOR_NOBODY)
                if not project_vars.open_to(db, person, found.project_id, action):
                    raise StepFailed(project_vars.NOT_THEIRS[action])
                if action == "read":
                    return project_vars.read(db, found.project_id, given, environment)
                try:
                    return project_vars.write(db, found, given["name"], given["value"], given["type"], environment,
                                              author_id=getattr(person, "id", None))  # whom it acts for, not who started
                    # it (code review, 13. 12.: a runner who started a version became the maker of its variable)
                except Invalid as refused:
                    raise StepFailed(refused.problems[0].message) from None

        def call_workflow(workflow_id: Any, items: list[Any], wait: bool) -> list[Any]:
            return self._call(execution_id, workflow_id, items, wait, stop, ends, used, file_max, files_max, secrets)

        context = walk.RunContext(
            **context_of, **limits, deadline=ends, cancelled=stop.is_set, save_file=save_file,
            open_file=lambda ref: self.files.open(execution_id, ref.id), respond=respond if answers or form_run else None,
            form_run=form_run, call_workflow=call_workflow, credential=credential, request_approval=request_approval,
            called_waiting=given is not None, debug=debug, variables=project_variables)
        return walk.run(definition, start_node_id=start, first_items=first, context=context, on_step=on_step,
                        stop_at=stop_at, reuse=reused, stop_before=stop_before, resume=resume)
