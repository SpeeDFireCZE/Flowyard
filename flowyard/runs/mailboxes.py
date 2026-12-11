# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks of the step Email received (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 4).

As the step Schedule (B3): in production while production is on, in UAT only while UAT and Schedule in UAT are
on. A look syncs the states with the workflows and claims each mailbox that is due as a schedule's slot
(UPDATE ... WHERE next_look_at = the time it saw), then reads the mailboxes outside a transaction. The first
look of a place (a credential and folder) only remembers where the mailbox is (its UIDVALIDITY and highest
UID): no flood of old mail. Each new mail - at most MAX_MAILS a look, oldest first - gets its run and moves
last_uid on in one transaction (UPDATE ... WHERE last_uid = the one it read): two servers never run a mail
twice, and a crash leaves a mail unrun only together with its UID, which the next look reads again. Marking
it read or moving it comes after (a crash there leaves it unread, never unrun). A look that fails runs
nothing and says why in the log once, until it fails otherwise or works again. The credential is used as
the version's author, as its runs use it (plan 21, acts_for).

After the review of plan 23: every answer of the server is checked (a NO is a failure, never data); the first
look takes the folder's UIDNEXT and new mail is searched for in parts of SEARCH_PART UIDs (a large folder's
answer passed imaplib's line limit); a look has a time and a size of its own (imapconnect.Budget); Move moves
only its mail (MOVE, or COPY and UID EXPUNGE of that mail, never a plain EXPUNGE); a credential that is no
mailbox, or another mailbox behind the same credential (`account`), is noticed; a failure no one foresaw is
said once by its kind only (a traceback can carry a mail's content); the server's poller reads mailboxes in a
pool of its own, a slow one never holding the others."""
from __future__ import annotations

import base64
import concurrent.futures
import contextlib
import hashlib
import imaplib
import io
import json
import logging
import re
import threading
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from .. import instance_settings, maintenance, nodes, roles, workflows
from ..i18n_keys import N_
from ..projects import FieldProblem, Invalid
from ..credentials import runtime
from ..engine import StepFailed
from ..nodes.base import uat_too
from ..models import MailState, User, Workflow, WorkflowVersion, utcnow
from ..nodes.services import failure, imapconnect, mailitem
from ..nodes import only_when
from .start import QueueFull, WorkflowGone, queue_run, switched_on

log = logging.getLogger("flowyard.runs")

POLL_SECONDS = 20
MAX_MAILS = 20  # a look
MAX_MAIL = 25 * 2**20  # a larger mail is passed over
MAX_LOOK = 100 * 2**20  # what one look reads
TIMEOUT = 60  # one answer of the server
LOOK_SECONDS = 120  # one look, whatever the server does
SEARCH_PART = 5000  # UIDs a search asks for at once
SEARCH_PARTS = 50  # parts of empty UIDs a look goes over
PARALLEL = 4  # mailboxes read at once (one slow server does not hold the others)
STEP = "emailTrigger"
# Said in the log only (never on a page): plain English
SAID_NO = "The mailbox answered {command} with: {detail}"
NOT_A_MAILBOX = "The credential is no mailbox (IMAP)."
QUEUE_FULL = "Too many runs of the workflow wait: the mail waits for the next look."
NOT_READ_BY_HAND = N_("The mailbox could not be read for a run by hand: {detail}")
TOO_LARGE_BY_HAND = N_("The newest email is larger than {mb} MB.")


class _Taken(Exception):
    """Another server ran this mail."""


def mailbox_name(name: str) -> str:
    """A folder's name as IMAP takes it: modified UTF-7 (RFC 3501, 5.1.3), quoted."""
    out: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            encoded = base64.b64encode("".join(pending).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{encoded}-")
            pending.clear()

    for sign in name:
        if 0x20 <= ord(sign) <= 0x7E:
            flush()
            out.append("&-" if sign == "&" else sign)
        else:
            pending.append(sign)
    flush()
    text = "".join(out)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _params(node: dict[str, Any]) -> dict[str, Any]:
    return nodes.REGISTRY[STEP].merged_params(node.get("params"))


def _wanted(db: Session) -> dict[tuple[int, str, str], tuple[str, str, dict[str, Any], WorkflowVersion]]:
    """(workflow, step, environment) -> (signature, place, the step, its version) of every mailbox looked at."""
    found = {}
    for workflow, environment, version in switched_on(db):
        for node in version.definition.get("nodes", []):
            credential = (node.get("credentials") or {}).get("mailbox") \
                if node.get("type") == STEP and uat_too(node, environment) else None
            if not credential:
                continue
            params = _params(node)
            found[(workflow.id, node["id"], environment)] = (
                _hash([params, credential, version.id, environment]), _hash([credential, params.get("folder")]),
                node, version)
    return found


def _sync(db: Session, now: datetime) -> dict[tuple[int, str, str], Any]:
    """The states as the workflows want them: a new one looks now, a changed one looks now (a new place starts
    again from its end), one no longer wanted gone."""
    wanted = _wanted(db)
    states = {(state.workflow_id, state.node_id, state.environment): state for state in db.scalars(select(MailState))}
    for key, state in states.items():
        if key not in wanted:
            db.execute(delete(MailState).where(MailState.id == state.id))
            if state.environment == "production":  # its notification state goes with it (review of plan 31, I6)
                from ..notifications import events

                events.forget(db, f"mail:{state.workflow_id}:{state.node_id}")
    for key, (signature, place, _node, _version) in wanted.items():
        state = states.get(key)
        if state is None:
            db.add(MailState(workflow_id=key[0], node_id=key[1], environment=key[2], signature=signature, place=place,
                             next_look_at=now))
        elif state.signature != signature:
            changes: dict[str, Any] = {"signature": signature, "next_look_at": now, "place": place}
            if state.place != place:
                changes.update(uid_validity=None, last_uid=None)
            db.execute(update(MailState).where(MailState.id == state.id, MailState.signature == state.signature)
                       .values(**changes).execution_options(synchronize_session=False))
    db.flush()
    return wanted


def _claim(db: Session, now: datetime, busy: frozenset[int] = frozenset()) -> list[dict[str, Any]]:
    """Sync, then claim the looks that are due (none still being read: `busy`); what each look needs to know."""
    if maintenance.on():  # the database moves (plan 48): nothing is looked at
        return []
    wanted = _sync(db, now)
    claimed = []
    due = db.execute(select(MailState.id, MailState.workflow_id, MailState.node_id, MailState.environment,
                            MailState.next_look_at).where(MailState.next_look_at <= now)
                     .order_by(MailState.next_look_at)).all()
    for state_id, workflow_id, node_id, environment, seen in due:
        found = wanted.get((workflow_id, node_id, environment))
        if found is None or state_id in busy:
            continue
        _signature, _place, node, version = found
        params = _params(node)
        every = params.get("every") if isinstance(params.get("every"), (int, float)) else 5
        taken = db.execute(update(MailState).where(MailState.id == state_id, MailState.next_look_at == seen)
                           .values(next_look_at=now + timedelta(minutes=max(1, min(1440, every))), last_look_at=now)
                           .execution_options(synchronize_session=False)).rowcount
        if taken:  # else another server looks
            claimed.append({"state": state_id, "workflow": workflow_id, "environment": environment, "node": node,
                            "params": params, "definition": version.definition, "number": version.number,
                            "saved_by": version.saved_by, "credential": node["credentials"]["mailbox"]})
    return claimed


def _said(database: Any, look: dict[str, Any], text: str | None) -> None:
    """A failure said in the log once (until it fails otherwise); None: it works again."""
    with database.session() as db:
        state = db.get(MailState, look["state"])
        if state is None or state.last_problem == (text[:255] if text else None):
            return
        if text:
            log.warning("the mailbox of the step %s of workflow %s (%s) was not read: %s", look["node"]["id"],
                        look["workflow"], look["environment"], text)
        state.last_problem = text[:255] if text else None
        from ..notifications import events  # plan 31: told on a change, in production

        events.mailbox_said(db, look["workflow"], look["node"], look["environment"], text)


def _text(failed: StepFailed, secrets: list[str]) -> str:
    try:
        text = failed.message.format(**failed.values)
    except (KeyError, IndexError, ValueError):
        text = failed.message
    return runtime.mask(text, secrets)


def _numbers(data: list[Any]) -> list[int]:
    return [int(one) for chunk in data if isinstance(chunk, bytes) for one in chunk.split() if one.isdigit()]


def _ok(command: str, answer: tuple[str, list[Any]]) -> list[Any]:
    """The data of an answer the server gave OK; StepFailed for any other (review of plan 23, C2: NO was read
    as data - every mail passed over, the words of an error taken for UIDs)."""
    typ, data = answer
    if typ != "OK":
        detail = b" ".join(chunk for chunk in data if isinstance(chunk, bytes)).decode("utf-8", "replace")
        raise StepFailed(SAID_NO, command=command, detail=detail[:200])
    return data


def _sizes(client: imaplib.IMAP4, uids: list[int]) -> dict[int, int]:
    data = _ok("FETCH", client.uid("FETCH", ",".join(map(str, uids)), "(RFC822.SIZE)"))
    found = {}
    for chunk in data:
        line = chunk[0] if isinstance(chunk, tuple) else chunk
        match = re.search(rb"UID (\d+).*?RFC822\.SIZE (\d+)|RFC822\.SIZE (\d+).*?UID (\d+)", line or b"")
        if match:
            uid, size = (match.group(1), match.group(2)) if match.group(1) else (match.group(4), match.group(3))
            found[int(uid)] = int(size)
    return found


def _body(client: imaplib.IMAP4, uid: int) -> bytes | None:
    data = _ok("FETCH", client.uid("FETCH", str(uid), "(BODY.PEEK[])"))
    for chunk in data:
        if isinstance(chunk, tuple) and len(chunk) == 2 and isinstance(chunk[1], bytes):
            return chunk[1]
    return None


def _move(db: Session, look: dict[str, Any], validity: int, previous: int | None, uid: int) -> bool:
    """last_uid from `previous` to `uid` in the caller's transaction; False when another server moved it first."""
    return bool(db.execute(update(MailState).where(MailState.id == look["state"], MailState.uid_validity == validity,
                                                   MailState.last_uid == previous).values(last_uid=uid)
                           .execution_options(synchronize_session=False)).rowcount)


def _moved_on(database: Any, look: dict[str, Any], validity: int, previous: int | None, uid: int) -> bool:
    """last_uid from `previous` to `uid` with no run (a mail gone or too large); False: another server did."""
    with database.session() as db:
        return _move(db, look, validity, previous, uid)


def _run(database: Any, files: Any, look: dict[str, Any], validity: int, previous: int, uid: int,
         fields: dict[str, Any], attachments: Any) -> int:
    """The run of one mail and last_uid moved on, in one transaction; _Taken when another server ran it."""
    with database.session() as db:
        if not _move(db, look, validity, previous, uid):
            raise _Taken()
        workflow = db.get(Workflow, look["workflow"])
        execution = queue_run(db, workflow, environment=look["environment"], start_node=look["node"],
                              definition=look["definition"], version_number=look["number"],
                              items=[{"json": {**fields, "attachments": []}}], while_on=True)
        attach(db, files, execution, fields, attachments, look["params"].get("attachments") is not False)
        return execution.id


def _after(client: imaplib.IMAP4, look: dict[str, Any], uid: int) -> None:
    """What happens to a mail once its run is queued: read, left, moved (a failure is said, the mail ran). Move
    moves this mail only: MOVE, or COPY, then this mail marked deleted and expunged by UID (UIDPLUS); a plain
    EXPUNGE would take every mail the person marked deleted (review of plan 23, I1)."""
    after = look["params"].get("after") or "read"
    typ = "OK"
    if after == "read":
        typ, _data = client.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
    elif after == "move":
        target = mailbox_name(str(look["params"].get("move_to") or ""))
        if "MOVE" in client.capabilities:
            typ, _data = client.uid("MOVE", str(uid), target)
        else:
            typ, _data = client.uid("COPY", str(uid), target)
            if typ == "OK":
                typ, _data = client.uid("STORE", str(uid), "+FLAGS", "(\\Deleted)")
            if typ == "OK" and "UIDPLUS" in client.capabilities:
                typ, _data = client.uid("EXPUNGE", str(uid))
    if typ != "OK":
        log.warning("a mail of workflow %s ran, but the mailbox did not let it be %s", look["workflow"],
                    "moved" if after == "move" else "marked as read")


def _remember(database: Any, look: dict[str, Any], read: tuple[Any, Any, Any], validity: int, highest: int,
              account: str) -> None:
    """Where a mailbox is, written only if no other server moved it on since it was read (review of plan 23, M3)."""
    known, last, known_account = read
    with database.session() as db:
        db.execute(update(MailState).where(MailState.id == look["state"],
                                           MailState.uid_validity.is_(None) if known is None else MailState.uid_validity == known,
                                           MailState.last_uid.is_(None) if last is None else MailState.last_uid == last,
                                           MailState.account.is_(None) if known_account is None
                                           else MailState.account == known_account)
                   .values(uid_validity=validity, last_uid=highest, account=account)
                   .execution_options(synchronize_session=False))


def _new_uids(database: Any, client: imaplib.IMAP4, look: dict[str, Any], validity: int, last: int,
              uidnext: int) -> tuple[list[int], int]:
    """The UIDs after `last`, oldest first (MAX_MAILS), searched in parts; empty parts below UIDNEXT are gone
    over (last_uid moved on: no mail comes to a UID below it) - (the UIDs, last_uid now)."""
    start = last + 1
    for _part in range(SEARCH_PARTS):
        end = start + SEARCH_PART - 1
        if not uidnext:  # a server that does not say UIDNEXT: one search to the end
            return sorted(u for u in _numbers(_ok("SEARCH", client.uid("SEARCH", f"UID {start}:*"))) if u > last)[:MAX_MAILS], last
        found = sorted(u for u in _numbers(_ok("SEARCH", client.uid("SEARCH", f"UID {start}:{end}"))) if start <= u <= end)
        if found or end >= uidnext - 1:
            return found[:MAX_MAILS], last
        if not _moved_on(database, look, validity, last, end):
            return [], last
        last, start = end, end + 1
    return [], last


def _read(database: Any, files: Any, client: imaplib.IMAP4, look: dict[str, Any], account: str) -> str | None:
    """The new mail of one mailbox run; what is to be said (QueueFull), None when all went well. `look["queued"]`
    gets the runs."""
    folder = str(look["params"].get("folder") or "INBOX")
    _ok("SELECT", client.select(mailbox_name(folder)))
    validity = (_numbers(client.response("UIDVALIDITY")[1]) or [0])[0]
    uidnext = (_numbers(client.response("UIDNEXT")[1]) or [0])[0]
    with database.session() as db:
        state = db.get(MailState, look["state"])
        if state is None:
            return None
        read = (state.uid_validity, state.last_uid, state.account)
    if read[0] != validity or read[1] is None or read[2] != account:  # a new place: where it is, nothing run
        highest = uidnext - 1 if uidnext else max(_numbers(_ok("SEARCH", client.uid("SEARCH", "UID", "*"))), default=0)
        _remember(database, look, read, validity, max(0, highest), account)
        return None
    uids, last = _new_uids(database, client, look, validity, read[1], uidnext)
    sizes = _sizes(client, uids) if uids else {}
    taken = 0
    for uid in uids:
        size = sizes.get(uid)
        raw = None
        if size is not None and size <= MAX_MAIL:
            if taken + size > MAX_LOOK:
                break  # the rest at the next look
            raw = _body(client, uid)
        if raw is None:  # gone since the search, given empty, or too large: passed over, and said
            log.warning("a mail of the mailbox of workflow %s was passed over: %s", look["workflow"],
                        "gone or empty" if size is None or size <= MAX_MAIL else f"{size // 2**20} MB")
            if not _moved_on(database, look, validity, last, uid):
                break
            last = uid
            continue
        taken += len(raw)
        fields, attachments = mailitem.read(raw)
        if not only_when.fits(look["params"], only_when.mail_values(fields)):  # plan 76: left as it is, not again
            if not _moved_on(database, look, validity, last, uid):
                break
            last = uid
            continue
        try:
            look["queued"].append(_run(database, files, look, validity, last, uid, fields, attachments))
        except _Taken:
            break
        except QueueFull:
            return QUEUE_FULL
        except WorkflowGone:
            break
        except DataError:  # what the database will not keep (it was made to): passed over, the others run
            log.warning("a mail of the mailbox of workflow %s could not be kept as a run and was passed over",
                        look["workflow"])
            if not _moved_on(database, look, validity, last, uid):
                break
            last = uid
            continue
        last = uid
        try:
            _after(client, look, uid)
        except (imaplib.IMAP4.error, OSError, EOFError):
            log.warning("a mail of workflow %s ran, but the mailbox did not answer to what then", look["workflow"])
    return None


def _look(database: Any, files: Any, box: Any, look: dict[str, Any], stopping: Any = lambda: False) -> list[int]:
    """One mailbox: its new mail's runs; a failure said once."""
    secrets: list[str] = []
    look["queued"] = []
    client = None
    try:
        with database.session() as db:
            saved_by = db.get(User, look["saved_by"]) if look["saved_by"] is not None else None
            person = saved_by if saved_by is not None and not saved_by.disabled else None
            values = runtime.values_for(db, box, person, look["environment"], look["credential"], look["workflow"])
            allowed = instance_settings.http_allowed_hosts(db)
        secrets = runtime.secrets_of(values)
        if values.kind != "imap":
            raise StepFailed(NOT_A_MAILBOX)
        account = _hash([values.get("host"), values.get("port"), values.get("security"), values.get("user")])
        client = imapconnect.connect(values, allowed, TIMEOUT,
                                     imapconnect.Budget(LOOK_SECONDS, MAX_LOOK + 2**20, MAX_MAIL, stopping))
        problem = _read(database, files, client, look, account)
    except StepFailed as failed:
        problem = _text(failed, secrets)
    except (imaplib.IMAP4.error, OSError, EOFError) as error:
        problem = _text(failure(error), secrets)
    except Exception as error:  # noqa: BLE001 - said by its kind only: its words can carry a mail's content
        problem = f"An unexpected {type(error).__name__}."
    finally:
        if client is not None:
            with contextlib.suppress(imaplib.IMAP4.error, OSError, EOFError, StepFailed):
                client.logout()
    _said(database, look, problem)
    return look["queued"]


def look(database: Any, files: Any, box: Any, now: datetime) -> list[int]:
    """One pass, waiting for each mailbox (the tests, the walk-through): the mailboxes that are due, read; the
    ids of the runs queued."""
    with database.session() as db:
        claimed = _claim(db, now)
    if not claimed:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        results = list(pool.map(lambda one: _look(database, files, box, one), claimed))
    return [run for found in results for run in found]



# --- a run by hand and the step's window (TODO, 3. 12.) ------------------------------------------------------

def newest(db: Session, box: Any, actor: User, workflow_id: int, node: dict[str, Any]) -> bytes | None:
    """The newest mail of the step's folder, for a run by hand in UAT, left unread (EXAMINE, BODY.PEEK): None when
    no mailbox is chosen or the folder is empty (the run takes the sample); Invalid in words when the mailbox cannot
    be read."""
    credential = (node.get("credentials") or {}).get("mailbox")
    if credential is None:
        return None
    params = _params(node)
    secrets: list[str] = []
    client = None
    try:
        values = runtime.values_for(db, box, actor, "uat", credential, workflow_id)
        secrets = runtime.secrets_of(values)
        if values.kind != "imap":
            raise StepFailed(NOT_A_MAILBOX)
        client = imapconnect.connect(values, instance_settings.http_allowed_hosts(db), TIMEOUT,
                                     imapconnect.Budget(LOOK_SECONDS, MAX_MAIL + 2**20, MAX_MAIL))
        _ok("EXAMINE", client.select(mailbox_name(str(params.get("folder") or "INBOX")), readonly=True))
        uids = _numbers(_ok("SEARCH", client.uid("SEARCH", "UID", "1:*")))
        if not uids:
            return None
        uid = max(uids)
        size = _sizes(client, [uid]).get(uid)
        if size is not None and size > MAX_MAIL:
            raise Invalid([FieldProblem(None, TOO_LARGE_BY_HAND, {"mb": MAX_MAIL // 2**20})])
        return _body(client, uid)
    except StepFailed as failed:
        raise Invalid([FieldProblem(None, NOT_READ_BY_HAND, {"detail": _text(failed, secrets)})]) from None
    except (imaplib.IMAP4.error, OSError, EOFError) as error:
        detail = runtime.mask(f"{type(error).__name__}: {error}"[:300], secrets)
        raise Invalid([FieldProblem(None, NOT_READ_BY_HAND, {"detail": detail})]) from None
    finally:
        if client is not None:
            with contextlib.suppress(imaplib.IMAP4.error, OSError, EOFError, StepFailed):
                client.logout()


def attach(db: Session, files: Any, execution: Any, fields: dict[str, Any], attachments: list[Any],
           with_files: bool) -> None:
    """The run's start item made of a mail read (mailitem.read), its attachments kept as the run's files."""
    left = instance_settings.run_files_max_bytes(db)
    file_max = instance_settings.file_max_bytes(db)

    def save(stream: io.BytesIO, name: str, mime: str) -> Any:
        nonlocal left
        ref = files.put(db, stream, execution_id=execution.id, name=name, mime=mime, max_bytes=file_max, run_left=left)
        left -= ref.size
        return ref

    try:
        execution.start_items = [mailitem.item(fields, attachments, save, with_files=with_files)]
    except BaseException:
        files.forget(execution.id)
        raise


def looks(db: Session, viewer: Any, workflow_id: int, node_id: str) -> dict[str, dict[str, Any]]:
    """For the step's window: each environment's last look, its failure (masked when it was said) and the next."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    roles.require_workflow(db, viewer, workflow, "viewer")
    found = db.scalars(select(MailState).where(MailState.workflow_id == workflow.id, MailState.node_id == node_id))
    return {state.environment: {"last_look_at": state.last_look_at.isoformat() if state.last_look_at else None,
                                "problem": state.last_problem, "next_look_at": state.next_look_at.isoformat()}
            for state in found}

class MailPoller:
    """The thread of the server that claims the looks every POLL_SECONDS and reads the mailboxes in a pool of
    its own: a pass never waits for a mailbox still being read (it is not claimed again until it is done), each
    look wakes the workers for its own runs, and stop() ends the looks at their next answer."""

    def __init__(self, database: Any, files: Any, box: Any, wake: Any = None, poll: float = POLL_SECONDS) -> None:
        self.database, self.files, self.box, self.wake, self.poll = database, files, box, wake, poll
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, name="flowyard-mailboxes", daemon=True)
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="flowyard-mail")
        self.busy: set[int] = set()
        self.lock = threading.Lock()

    def _loop(self) -> None:
        while not self.stopped.wait(self.poll):
            try:
                with self.lock:
                    busy = frozenset(self.busy)
                with self.database.session() as db:
                    claimed = _claim(db, utcnow(), busy)
                for one in claimed:
                    with self.lock:
                        self.busy.add(one["state"])
                    self.pool.submit(self._one, one)
            except Exception as error:  # noqa: BLE001 - the next pass tries again
                log.warning("a look at the mailboxes failed: %s", type(error).__name__)

    def _one(self, one: dict[str, Any]) -> None:
        try:
            if _look(self.database, self.files, self.box, one, self.stopped.is_set) and self.wake is not None:
                self.wake()
        finally:
            with self.lock:
                self.busy.discard(one["state"])

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread.is_alive():
            self.thread.join(10)
        self.pool.shutdown(wait=False, cancel_futures=True)
