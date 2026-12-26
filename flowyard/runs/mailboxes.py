# SPDX-License-Identifier: AGPL-3.0-or-later
"""The looks of the step Email received (spec 2026-11-29-flowyard-email-trigger-design.md; plan 23, Task 4).

As the step Schedule (B3): in production while production is on, in UAT only while UAT and Schedule in UAT are
on. A look syncs the states with the workflows and claims each mailbox that is due as a schedule's slot
(UPDATE ... WHERE next_look_at = the time it saw), then reads the mailboxes outside a transaction. The first
look of a place (a credential and folder) only remembers where the mailbox is (its UIDVALIDITY and highest
UID): no flood of old mail. Each new mail - at most MAX_MAILS a look, oldest first - gets its run and moves
last_uid on in one transaction (UPDATE ... WHERE last_uid = the one it read): two servers never run a mail
twice, and a crash leaves a mail unrun only together with its UID, which the next look reads again. Marking
it read or moving it comes after (a crash there leaves it unread, never unrun); it is moved only once every other
look at the folder had it. A look that took all it may is followed by another at once. A look that fails runs
nothing and says why in the log once, until it fails otherwise or works again. The credential is used as
the version's author, as its runs use it (plan 21, acts_for).

After the review of plan 23: every answer of the server is checked (a NO is a failure, never data); the first
look takes the folder's UIDNEXT and new mail is searched for in parts of SEARCH_PART UIDs (a large folder's
answer passed imaplib's line limit); a look has a time and a size of its own (imapconnect.Budget); Move moves
only its mail (MOVE, or COPY and UID EXPUNGE of that mail, never a plain EXPUNGE); a credential that is no
mailbox, or another mailbox behind the same credential (`account`), is noticed; a failure no one foresaw is
said once by its kind only (a traceback can carry a mail's content)."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import imaplib
import io
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from .. import authors, instance_settings, maintenance, nodes, workflows
from ..i18n_keys import N_
from ..projects import FieldProblem, Invalid
from ..credentials import runtime
from ..engine import StepFailed
from ..nodes.base import uat_too
from ..models import MailState, User
from ..nodes.services import failure, imapconnect, mailitem
from ..nodes import only_when
from ..notifications import events
from ..whole_numbers import is_number
from .pollers import Poller
from .start import QueueFull, Start, WorkflowGone, queue_start, starts_on

log = logging.getLogger("flowyard.runs")

POLL_SECONDS = 20
MAX_MAILS = 20  # a look
MAX_MAIL = 25 * 2**20  # a larger mail is passed over
MAX_LOOK = 100 * 2**20  # what one look reads
TIMEOUT = 60  # one answer of the server
LOOK_SECONDS = 120  # one look, whatever the server does
UID, SIZE = re.compile(rb"UID (\d{1,10})"), re.compile(rb"RFC822\.SIZE (\d{1,18})")
SEARCH_PART = 5000  # UIDs a search asks for at once
SEARCH_PARTS = 50  # parts of empty UIDs a look goes over
SLOW_MAIL = 2**20  # a mail larger than this that takes all the time of two looks in a row is passed over
WAITED_FOR = timedelta(days=1)  # a look that fails is waited for so long before a mail is moved away
STEP = "emailTrigger"
# Said in the log only (never on a page): plain English
SAID_NO = "The mailbox answered {command} with: {detail}"
NOT_A_MAILBOX = "The credential is no mailbox (IMAP)."
QUEUE_FULL = "Too many runs of the workflow wait: the mail waits for the next look."
NOT_READ_BY_HAND = N_("The mailbox could not be read for a run by hand: {detail}")
TOO_LARGE_BY_HAND = N_("The newest email is larger than {mb} MB.")


class _Taken(Exception):
    """Another server ran this mail, or the database began to move (the new one runs it)."""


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


def _wanted(db: Session) -> dict[tuple[int, str, str], tuple[str, str, Start]]:
    """(workflow, step, environment) -> (signature, place, its start) of every mailbox looked at."""
    found = {}
    for one in starts_on(db, STEP):
        credential = (one.node.get("credentials") or {}).get("mailbox") if uat_too(one.node, one.environment) else None
        if not credential:
            continue
        params = _params(one.node)
        found[(one.workflow_id, one.node["id"], one.environment)] = (
            _hash([params, credential, one.version_id, one.environment]), _hash([credential, params.get("folder")]), one)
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
                events.forget(db, f"mail:{state.workflow_id}:{state.node_id}")
    for key, (signature, place, _start) in wanted.items():
        state = states.get(key)
        if state is None:
            db.add(MailState(workflow_id=key[0], node_id=key[1], environment=key[2], signature=signature, place=place,
                             next_look_at=now))
        elif state.signature != signature:
            changes: dict[str, Any] = {"signature": signature, "next_look_at": now, "place": place}
            if state.place != place:
                changes.update(uid_validity=None, last_uid=None, to_move=None)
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
        params = _params(found[2].node)
        every = params["every"] if is_number(params["every"]) else 5
        held = now + timedelta(minutes=max(1, min(1440, every)))
        taken = db.execute(update(MailState).where(MailState.id == state_id, MailState.next_look_at == seen)
                           .values(next_look_at=held, last_look_at=now)
                           .execution_options(synchronize_session=False)).rowcount
        if taken:  # else another server looks
            claimed.append({"id": state_id, "start": found[2], "params": params, "at": now, "held": held})
    return claimed


def _due_again(db: Session, look: dict[str, Any], now: datetime) -> None:
    """The next look at the place at once: there was more than one look takes, or this one was cut by a stop."""
    db.execute(update(MailState).where(MailState.id == look["id"], MailState.next_look_at == look["held"])
               .values(next_look_at=now).execution_options(synchronize_session=False))


def _said(database: Any, look: dict[str, Any], text: str | None) -> None:
    """A failure said in the log once (until it fails otherwise); None: it works again."""
    start, kept = look["start"], text[:255] if text else None
    with database.session() as db:
        state = db.get(MailState, look["id"])
        if state is None or state.last_problem == kept:
            return
        if text:
            log.warning("the mailbox of the step %s of workflow %s (%s) was not read: %s", start.node["id"],
                        start.workflow_id, start.environment, text)
        state.last_problem = kept
        state.failing_since = (state.failing_since or look["at"]) if kept else None
        events.mailbox_said(db, start.workflow_id, start.node, start.environment, text)  # plan 31: told on a change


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
        uid, size = UID.search(line or b""), SIZE.search(line or b"")  # in either order
        if uid and size:
            found[int(uid.group(1))] = int(size.group(1))
    return found


def _body(client: imaplib.IMAP4, uid: int) -> bytes | None:
    data = _ok("FETCH", client.uid("FETCH", str(uid), "(BODY.PEEK[])"))
    for chunk in data:
        if isinstance(chunk, tuple) and len(chunk) == 2 and isinstance(chunk[1], bytes):
            return chunk[1]
    return None


def _move(db: Session, look: dict[str, Any], validity: int, previous: int | None, uid: int) -> bool:
    """last_uid from `previous` to `uid` in the caller's transaction; False when another server moved it first."""
    return bool(db.execute(update(MailState).where(MailState.id == look["id"], MailState.uid_validity == validity,
                                                   MailState.last_uid == previous).values(last_uid=uid)
                           .execution_options(synchronize_session=False)).rowcount)


def _passed_over(database: Any, look: dict[str, Any], validity: int, previous: int, uid: int, why: str | None) -> bool:
    """last_uid from `previous` to `uid` with no run, `why` said; False: another server did."""
    if why:
        log.warning("a mail of the mailbox of workflow %s was passed over: %s", look["start"].workflow_id, why)
    with database.session() as db:
        return _move(db, look, validity, previous, uid)


def _others_behind(db: Session, look: dict[str, Any], validity: int, uid: int) -> bool:
    """Whether another look at the folder (UAT's beside production's, another workflow's) has not had the mail yet: moved
    away now, it would never find it. One that has failed for longer than WAITED_FOR holds nobody up."""
    return db.scalar(select(MailState.id).where(
        MailState.mailbox == look["mailbox"], MailState.id != look["id"], MailState.uid_validity == validity,
        MailState.last_uid < uid, or_(MailState.last_problem.is_(None), MailState.last_problem == QUEUE_FULL,
                                      MailState.failing_since > look["at"] - WAITED_FOR)).limit(1)) is not None


def _run(database: Any, files: Any, look: dict[str, Any], validity: int, previous: int, uid: int,
         fields: dict[str, Any], attachments: Any) -> bool:
    """The run of one mail and last_uid moved on, in one transaction (_Taken when another server ran it); whether the
    mail may be moved away now, else it is kept to be moved later."""
    with database.session() as db:
        if maintenance.on() or not _move(db, look, validity, previous, uid):
            raise _Taken()
        execution = queue_start(db, look["start"], [{"json": {**fields, "attachments": []}}])
        attach(db, files, execution, fields, attachments, look["params"].get("attachments") is not False)
        look["queued"].append(execution.id)
        waits = look["params"].get("after") == "move" and _others_behind(db, look, validity, uid)
        if waits:
            state = db.get(MailState, look["id"])
            state.to_move = [*(state.to_move or []), uid]
        return not waits


def _after(client: imaplib.IMAP4, look: dict[str, Any], uid: int) -> bool:
    """What happens to a mail once its run is queued: read, left, moved; whether the mailbox did it (said when not, the
    mail ran). Move moves this mail only: MOVE, or COPY, then this mail marked deleted and expunged by UID (UIDPLUS); a
    plain EXPUNGE would take every mail the person marked deleted (review of plan 23, I1)."""
    after = look["params"].get("after") or "read"
    typ = "OK"
    try:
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
    except imapconnect.BROKEN:  # an answer BAD, a connection dropped
        typ = "BAD"
    if typ != "OK":
        log.warning("a mail of workflow %s ran, but the mailbox did not let it be %s", look["start"].workflow_id,
                    "moved" if after == "move" else "marked as read")
    return typ == "OK"


def _move_waiting(database: Any, client: imaplib.IMAP4, look: dict[str, Any], validity: int, waiting: list[int]) -> None:
    """The mails that ran before and waited for the other looks at the folder, moved now that all have had them. Each is
    tried once: what the mailbox does not move stays there, and the rest goes at the next look."""
    with database.session() as db:
        ready = [uid for uid in waiting if not _others_behind(db, look, validity, uid)]
    for uid in ready:
        waiting = [one for one in waiting if one != uid]
        with database.session() as db:
            db.execute(update(MailState).where(MailState.id == look["id"]).values(to_move=waiting or None)
                       .execution_options(synchronize_session=False))
        if not _after(client, look, uid):
            return


def _remember(database: Any, look: dict[str, Any], read: tuple[Any, Any, Any], validity: int, highest: int,
              account: str) -> None:
    """Where a mailbox is, written only if no other server moved it on since it was read (review of plan 23, M3)."""
    known, last, known_account = read
    with database.session() as db:
        db.execute(update(MailState).where(MailState.id == look["id"], MailState.uid_validity == known,
                                           MailState.last_uid == last, MailState.account == known_account)
                   .values(uid_validity=validity, last_uid=highest, account=account, mailbox=look["mailbox"], to_move=None)
                   .execution_options(synchronize_session=False))


def _new_uids(database: Any, client: imaplib.IMAP4, look: dict[str, Any], validity: int, last: int,
              uidnext: int) -> tuple[list[int], int]:
    """The UIDs after `last`, oldest first, searched in parts; empty parts below UIDNEXT are gone over (last_uid
    moved on: no mail comes to a UID below it) - (the UIDs, last_uid now)."""
    if not uidnext:  # a server that does not say UIDNEXT: one search to the end
        return sorted(u for u in _numbers(_ok("SEARCH", client.uid("SEARCH", f"UID {last + 1}:*"))) if u > last), last
    for _part in range(SEARCH_PARTS):
        end = last + SEARCH_PART
        found = _numbers(_ok("SEARCH", client.uid("SEARCH", f"UID {last + 1}:{end}")))
        found = sorted(u for u in found if last < u <= end)
        if found or end >= uidnext - 1:
            return found, last
        if not _passed_over(database, look, validity, last, end, None):
            return [], last
        last = end
    look["more"] = True
    return [], last


def _read(database: Any, files: Any, client: imaplib.IMAP4, look: dict[str, Any], account: str,
          stopping: Any) -> str | None:
    """The new mail of one mailbox run; what is to be said (QueueFull), None when all went well. `look["queued"]`
    gets the runs, `look["more"]` whether more waits than one look takes."""
    folder = str(look["params"].get("folder") or "INBOX")
    look["mailbox"] = _hash([account, folder])
    _ok("SELECT", client.select(mailbox_name(folder)))
    validity = (_numbers(client.response("UIDVALIDITY")[1]) or [0])[0]
    uidnext = (_numbers(client.response("UIDNEXT")[1]) or [0])[0]
    with database.session() as db:
        state = db.get(MailState, look["id"])
        if state is None:
            return None
        read, before, waiting = (state.uid_validity, state.last_uid, state.account), state.last_problem, state.to_move
        if state.mailbox is None and state.account == account:  # a state of before the looks knew each other
            state.mailbox = look["mailbox"]
    if read[0] != validity or read[1] is None or read[2] != account:  # a new place: where it is, nothing run
        highest = uidnext - 1 if uidnext else max(_numbers(_ok("SEARCH", client.uid("SEARCH", "UID", "*"))), default=0)
        _remember(database, look, read, validity, max(0, highest), account)
        return None
    if waiting:
        _move_waiting(database, client, look, validity, waiting)
    found, last = _new_uids(database, client, look, validity, read[1], uidnext)
    uids = found[:MAX_MAILS]
    look["more"] = look["more"] or len(found) > MAX_MAILS
    sizes = _sizes(client, uids) if uids else {}
    taken = 0
    for uid in uids:
        size, why = sizes.get(uid), None
        if size is not None and size <= MAX_MAIL and taken + size > MAX_LOOK:
            look["more"] = True
            break
        try:
            raw = _body(client, uid) if size is not None and size <= MAX_MAIL else None
        except imapconnect.MailTooLarge:
            raw, why = None, "larger than its server said"
        except StepFailed as failed:
            if failed.message == imapconnect.TOO_MUCH and taken:  # all a look reads, by the server's own sizes less
                look["more"] = True
                break
            slow = failed.message == imapconnect.TOO_LONG and before == failed.words() and size > SLOW_MAIL
            if taken or not slow or stopping():
                raise
            raw, why = None, "it took all the time of two looks"
        if raw is None:  # gone since the search, given empty, too large or too slow
            spent, why = why is not None, why or ("gone or empty" if size is None or size <= MAX_MAIL
                                                  else f"{size // 2**20} MB")
            if not _passed_over(database, look, validity, last, uid, why):
                break
            last = uid
            if spent:  # its connection holds the rest of the mail: the others at the next pass
                look["more"] = True
                break
            continue
        taken += len(raw)
        fields, attachments = mailitem.read(raw)
        if not only_when.fits(look["params"], only_when.mail_values(fields)):  # plan 76: left as it is, not again
            if not _passed_over(database, look, validity, last, uid, None):
                break
            last = uid
            continue
        try:
            may_move = _run(database, files, look, validity, last, uid, fields, attachments)
        except (_Taken, WorkflowGone):
            break
        except QueueFull:
            return QUEUE_FULL
        except DataError:  # what the database will not keep (it was made to): passed over, the others run
            if not _passed_over(database, look, validity, last, uid, "it could not be kept as a run"):
                break
            last = uid
            continue
        last = uid
        if may_move:
            _after(client, look, uid)
    return None


def _signed_in(values: Any, allowed: list[str], most: int,
               stopping: Any = lambda: False) -> contextlib.AbstractContextManager[imaplib.IMAP4]:
    """The mailbox of a credential for one look, which reads `most` bytes of mail."""
    if values.kind != "imap":
        raise StepFailed(NOT_A_MAILBOX)
    return imapconnect.signed_in(values, allowed, TIMEOUT,
                                 imapconnect.Budget(LOOK_SECONDS, most + 2**20, MAX_MAIL, stopping))


def _look(database: Any, files: Any, box: Any, look: dict[str, Any], stopping: Any) -> list[int]:
    """One mailbox: its new mail's runs; a failure said once. A look cut by the server's stop is none (the poller gives
    it back)."""
    secrets: list[str] = []
    look["queued"], look["more"], start = [], False, look["start"]
    try:
        with database.session() as db:
            person = authors.of_kept(db, start.workflow_id, start.number, None)  # plan 82
            read = runtime.reader(db, box, person, start.environment, start.node["credentials"]["mailbox"],
                                  start.workflow_id, for_run=True)
            allowed = instance_settings.http_allowed_hosts(db)
        values = read()
        secrets = runtime.secrets_of(values)
        account = _hash([values.get("host"), values.get("port"), values.get("security"), values.get("user")])
        with _signed_in(values, allowed, MAX_LOOK, stopping) as client:
            problem = _read(database, files, client, look, account, stopping)
    except StepFailed as failed:
        problem = runtime.mask(failed.words(), secrets)
    except imapconnect.BROKEN as error:
        problem = failure(error, values).words()
    except Exception as error:  # noqa: BLE001 - said by its kind only: its words can carry a mail's content
        problem = f"An unexpected {type(error).__name__}."
    if stopping():
        return look["queued"]
    _said(database, look, problem)
    if look["more"]:
        with database.session() as db:
            _due_again(db, look, look["at"])
    return look["queued"]


def poller(database: Any, files: Any, box: Any, wake: Any = None) -> Poller:
    return Poller("mailboxes", database, claim=_claim, give_back=_due_again, every=POLL_SECONDS, wake=wake,
                  look=lambda look, stopping: _look(database, files, box, look, stopping))


# --- a run by hand and the step's window (TODO, 3. 12.) ------------------------------------------------------

def newest(db: Session, box: Any, actor: User, workflow_id: int, node: dict[str, Any]) -> bytes | None:
    """The newest mail of the step's folder, for a run by hand in UAT, left unread (EXAMINE, BODY.PEEK): None when
    no mailbox is chosen or the folder is empty (the run takes the sample); Invalid in words when the mailbox cannot
    be read."""
    credential = (node.get("credentials") or {}).get("mailbox")
    if credential is None:
        return None
    secrets: list[str] = []
    try:
        read, allowed = runtime.reader(db, box, actor, "uat", credential, workflow_id), instance_settings.http_allowed_hosts(db)
        db.commit()  # nothing is written yet: the vault and the mail server take their time
        values = read()
        secrets = runtime.secrets_of(values)
        with _signed_in(values, allowed, MAX_MAIL) as client:
            _ok("EXAMINE", client.select(mailbox_name(str(_params(node).get("folder") or "INBOX")), readonly=True))
            uid = max(_numbers(_ok("SEARCH", client.uid("SEARCH", "UID", "*"))), default=None)
            if uid is None:
                return None
            size = _sizes(client, [uid]).get(uid)
            if size is not None and size > MAX_MAIL:
                raise Invalid([FieldProblem(None, TOO_LARGE_BY_HAND, {"mb": MAX_MAIL // 2**20})])
            return _body(client, uid)
    except StepFailed as failed:
        raise Invalid([FieldProblem(None, NOT_READ_BY_HAND, {"detail": runtime.mask(failed.words(), secrets)})]) from None
    except imapconnect.BROKEN as error:
        detail = runtime.mask(f"{type(error).__name__}: {error}", secrets)[:300]
        raise Invalid([FieldProblem(None, NOT_READ_BY_HAND, {"detail": detail})]) from None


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
    found = db.scalars(select(MailState).where(MailState.workflow_id == workflow.id, MailState.node_id == node_id))
    return {state.environment: {"last_look_at": state.last_look_at.isoformat() if state.last_look_at else None,
                                "problem": state.last_problem, "next_look_at": state.next_look_at.isoformat()}
            for state in found}
