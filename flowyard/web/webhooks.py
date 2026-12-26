# SPDX-License-Identifier: AGPL-3.0-or-later
"""Webhooks (design of runs, B3, B12): /webhook/{path} runs the production version of the workflow
that holds the path when production is on, /webhook-uat/{path} its UAT version when UAT is on, and
/webhook-test/{path} the editor's content once while somebody listens (runs/webhook_tests.py; plan
18); anything else is 404, as for a path nobody holds, and another method than the step's is 405.

The call becomes the first item: its body (JSON, the fields of a form, or text, by a checked
Content-Type; any other body is a file), its query, its headers without Authorization,
Proxy-Authorization and Cookie, the method and the path; the files of a multipart form go to the
item's files (flowyard.files) within the caps of a file and of a run. A body is read and counted as
it comes, chunked or not: over MAX_BODY (a form with files: the cap of a file and MAX_BODY, and its
text fields together MAX_BODY) it is 413 and nothing runs. The run is queued only while the workflow
is out of the trash and its environment on; a version saved while the call came in is asked once more.
The answer is 202 at once, or after the last step (the step's Answer) the first item of the last step
that ran, waiting at most WAIT_SECONDS by the clock. These addresses need no session, no CSRF and no
X-Flowyard, read no cookie and set none (web/__init__.py lets them through)."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select, update
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.types import JSON
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from .. import maintenance, webhook_auth
from ..engine import StepFailed
from ..files import FileTooLarge, RunFilesFull
from ..models import Execution
from ..nodes import respond as respond_step
from ..nodes.services import jira_trigger
from ..runs import jira_hooks, webhook_tokens
from ..runs.start import QueueFull, WorkflowGone
from . import call_bodies, outside
from .base import BUSY_RETRY_AFTER, client_ip

log = logging.getLogger(__name__)
# Jira's calls (plan 70): the step's token in the query; Jira Cloud's signature by the registration's own secret
JIRA_SIGNATURE = {"signature_header": "X-Hub-Signature", "signature_algorithm": "sha256",
                  "signature_encoding": "hex", "signature_prefix": "sha256="}

router = APIRouter()

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
WAIT_SECONDS = 60.0  # an answer after the last step waits at most this
LOOK_EVERY = (0.1, 1.0)  # the wait looks at the run first this often, then less often, up to this
DROPPED = {"authorization", "proxy-authorization", "cookie"}
TRY_AGAIN = {"Retry-After": "60"}


def _refused(code: int, error: str, why: str, headers: dict[str, str] | None = None) -> JSONResponse:
    answer = JSONResponse({"error": error}, status_code=code, headers=headers)
    answer.flowyard_why = why  # type: ignore[attr-defined] - read by _answer, which logs it
    return answer


def _authorized(request: Request, found: dict[str, Any], raw: Any) -> bool:
    """Whether the caller proved itself as the step wants (plan 40): a token (plan 28) for the address called, the
    user and password of a credential, or the HMAC of the raw body; a refused test call leaves the listener listening
    (its run is never queued)."""
    if _is_jira(found):
        return _jira_authorized(request, found, raw)
    params = found["hook"].get("params") or {}
    method = webhook_auth.method_of(params)
    if method == "none":
        return True
    if method == "token":
        with request.app.state.database.session() as db:
            return webhook_tokens.matches(db, request.app.state.secret_box, found["workflow_id"], found["node_id"],
                                          found["environment"], request.headers.get("authorization"))
    values = outside.credential_values(request, found, webhook_auth.credential_of(found["hook"]))
    if method == "basic":
        return webhook_auth.basic_ok(values, request.headers.get("authorization"))
    return webhook_auth.signature_ok(values, params, request.headers, b"" if raw is None else raw)


def _is_jira(found: dict[str, Any]) -> bool:
    """Whether the address called is a Jira: event step's (plan 70), not a Webhook's."""
    return found["hook"].get("type") == "jiraTrigger"


def _jira_authorized(request: Request, found: dict[str, Any], raw: Any) -> bool:
    """A Jira: event's call (plan 70): the step's token in the query; where Flowyard registered it through Jira Cloud,
    Jira's signature by the registration's own secret (never the token, which logs and Jira's settings show: review
    of plans 69-73), required once a signed call came. A step set up by hand has no secret to check a signature by."""
    where = (found["workflow_id"], found["node_id"], found["environment"])
    with request.app.state.database.session() as db:
        allowed = webhook_tokens.matches_token(db, request.app.state.secret_box, *where,
                                               request.query_params.get("token") or "")
        secret, required = jira_hooks.signing(db, request.app.state.secret_box, *where)
        if allowed and secret and request.headers.get(JIRA_SIGNATURE["signature_header"]):
            allowed = webhook_auth.signature_ok({"secret": secret}, JIRA_SIGNATURE, request.headers, raw)
            if allowed and not required:  # Jira signs: from now on an unsigned call is refused
                jira_hooks.signature_came(db, *where)
        elif allowed:
            allowed = not required
    return allowed


def _query(request: Request) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, value in request.query_params.multi_items():
        call_bodies.add_value(found, name, value)
    return found


# Every answer of a webhook address is sandboxed: an answer of Respond to webhook may say it is HTML or
# JavaScript, and it must run nothing in Flowyard's origin (review of plan 18, C1; as the run files).
SANDBOX = {"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"}


async def _answer(request: Request, environment: str, path: str) -> Response:
    broke = None
    try:
        answer = await _answered_call(request, environment, path)
    except ClientDisconnect:  # there is nobody to answer
        raise
    except HTTPException as late:  # of its body alone (body_limit.py)
        answer = _refused(late.status_code, "timeout", "its body did not come in time")
    except PoolTimeout:
        answer = _refused(503, "busy", "no free connection to the database", {"Retry-After": BUSY_RETRY_AFTER})
    except Exception as error:  # noqa: BLE001 - answered as a webhook answers, its traceback said with its line
        broke, answer = error, _refused(500, "server_error", f"an unexpected {type(error).__name__}")
    answer.headers.update(SANDBOX)
    why = getattr(answer, "flowyard_why", None)
    if why:  # a call that ran nothing, in the log (plan 75)
        request.app.state.webhook_misses.note(
            environment, outside.folded_path(path), request.method, answer.status_code, why, client_ip(request),
            time.monotonic(), known=why not in (outside.NO_PATH, outside.NOT_LISTENING),  # a scan's lines apart
            broke=broke)
    return answer


async def _answered_call(request: Request, environment: str, path: str) -> Response:
    found = await run_in_threadpool(outside.find, request.app.state.database, environment, "webhook", path,
                                    request.method)
    if isinstance(found, str):
        return _refused(405, "method_not_allowed", found) if found == outside.METHOD else \
            _refused(404, "not_found", found)
    method = "jira" if _is_jira(found) else webhook_auth.method_of(found["hook"].get("params"))
    cap = None  # how much of the body is read before the check, which needs it
    if method == "jira":  # Jira Cloud signs the body
        cap = call_bodies.MAX_BODY
    elif method == "hmac":
        if not request.headers.get(webhook_auth.signature_header(found["hook"].get("params") or {})):
            return _refused(401, "unauthorized", "no signature")  # no signature: its body is not read
        # before the check, a body that is no form with files is read up to MAX_BODY only (review of the night, I2)
        files = found["file_max"] if call_bodies.kind_of(request) == call_bodies.MULTIPART else 0
        cap = files + call_bodies.MAX_BODY
    raw = None
    try:
        if cap is not None:
            raw, request = await call_bodies.kept(request, cap)
        return await _checked_call(request, found, method, raw)
    except call_bodies.TooLarge:
        return _refused(413, "too_large", "its body is too large")
    except outside.CredentialUnread as unread:  # never the caller's fault: it tries again later
        return _refused(503, "unavailable", f"its credential cannot be read: {unread}", TRY_AGAIN)
    except outside.Moving:
        return _refused(503, "maintenance", "the database moves", {"Retry-After": maintenance.RETRY_AFTER})
    finally:
        if raw is not None:
            raw.close()


def _queued(request: Request, found: dict[str, Any], item: dict[str, Any], files: list[call_bodies.File],
            raw: Any) -> tuple[dict[str, Any], int]:
    """(the step that answers, its run): a version saved while the call came in takes it, when the caller proves
    itself to that one too; else WorkflowGone."""
    try:
        return found, outside.queue(request, found, item, files)
    except WorkflowGone:
        now = outside.find(request.app.state.database, found["environment"], "webhook", found["path"], request.method)
        if isinstance(now, str) or _is_jira(now) != _is_jira(found) or not _authorized(request, now, raw):
            raise
        return now, outside.queue(request, now, item, files)


async def _checked_call(request: Request, found: dict[str, Any], method: str, raw: Any) -> Response:
    """The call once its body is at hand: the proof, the body, the run, the answer."""
    tries, client = request.app.state.password_tries, client_ip(request)
    step = f"hook {found['workflow_id']}:{found['node_id']}"
    if method == "basic" and tries.blocked(client, step):  # the one proof a person thought up
        return _refused(429, "too_many_tries", "too many wrong passwords from its address", TRY_AGAIN)
    if not await run_in_threadpool(_authorized, request, found, raw):
        if method == "basic":
            tries.count(client, step)
        challenge = {"token": "Bearer", "basic": 'Basic realm="Flowyard"'}.get(method)
        return _refused(401, "unauthorized", "the caller did not prove itself",
                        {"WWW-Authenticate": challenge} if challenge else None)
    try:
        body, files = await call_bodies.read(request, found["file_max"])
    except call_bodies.Unreadable as unreadable:
        return _refused(400, str(unreadable), str(unreadable))
    if _is_jira(found):  # Jira's event; never the query, which holds the token
        item = jira_trigger.item_of(body)
    else:
        item = {"json": {"body": body, "query": _query(request),
                         "headers": {name: value for name, value in request.headers.items() if name not in DROPPED},
                         "method": request.method, "path": found["path"],
                         # the address it came to, as it came: a public one or a cluster's own (the owner, 11. 12.);
                         # the token is in a header, never in it
                         "url": str(request.url)}}
    try:
        found, execution_id = await run_in_threadpool(_queued, request, found, item, files, raw)
    except WorkflowGone:  # to the trash or switched off while the call came in
        return _refused(404, "not_found", "its workflow went to the trash or was turned off meanwhile")
    except QueueFull:
        return _refused(429, "too_many_runs", "too many of its runs are waiting")
    except (FileTooLarge, RunFilesFull):
        return _refused(413, "too_large", "its files are too large")
    except StepFailed:  # deeper than a run's data may nest
        return _refused(400, call_bodies.TOO_DEEP, call_bodies.TOO_DEEP)
    finally:
        for *_, readable in files:  # the upload's temporary files, now copied (review, M7)
            readable.close()
    request.app.state.workers.wake()
    respond = (found["hook"].get("params") or {}).get("respond")
    if respond not in ("after_last", "respond_step"):
        return JSONResponse({"status": "accepted"}, status_code=202)
    return await _wait_for_answer(request, execution_id,
                                  "no_answer" if respond == "respond_step" else "the workflow failed")


def _answered(database: Any, execution_id: int, give_up: bool = False) -> dict[str, Any] | str | None:
    """The answer the run gave its call (Respond to webhook, or the worker after the last step; runs/workers.py), else
    "waiting" (for an approval) or "ended" without one, None while it goes on. With `give_up` nobody waits any more:
    an answer that comes later is not kept."""
    with database.session() as db:
        found = db.execute(select(Execution.status, Execution.response).where(Execution.id == execution_id)).one_or_none()
        if found is None:
            return "ended"
        if found.response is not None or give_up:  # given to the call, then not kept (review of plan 18, M12)
            db.execute(update(Execution).where(Execution.id == execution_id).values(response=JSON.NULL)
                       .execution_options(synchronize_session=False))
        if found.response is not None:
            return found.response
        if found.status in ("queued", "running"):
            return None
        return "waiting" if found.status == "waiting" else "ended"


def _answer_of(answer: dict[str, Any]) -> Response:
    """The call's answer as Respond to webhook gave it: its headers checked here too, where the answer is made (the
    step checks them; security audit of 12. 12.: an answer made past the step carried any)."""
    headers = {name: value for name, value in answer.get("headers", [])
               if isinstance(name, str) and isinstance(value, str) and respond_step.allowed_header(name, value)}
    if answer.get("kind") == "json":
        return JSONResponse(answer.get("body"), status_code=answer["code"], headers=headers)
    if answer.get("kind") == "text":
        return Response(str(answer.get("body") or ""), status_code=answer["code"], headers=headers,
                        media_type="text/plain; charset=utf-8")
    return Response(status_code=answer["code"], headers=headers)


async def _wait_for_answer(request: Request, execution_id: int, without: str) -> Response:
    """The answer of the run, or the error `without` when it ends with none: the run is looked at every LOOK_EVERY[0]
    seconds, then less often, until WAIT_SECONDS by the clock (review of plan 13, M7: the pool of threads is
    shared)."""
    deadline, pause = time.monotonic() + WAIT_SECONDS, LOOK_EVERY[0]
    while True:
        left = deadline - time.monotonic()
        given = await run_in_threadpool(_answered, request.app.state.database, execution_id, left <= 0)
        if isinstance(given, dict):
            return _answer_of(given)
        if given == "waiting":  # for an approval (plan 35): the call learns so, the run goes on later
            return JSONResponse({"status": "waiting"}, status_code=202)
        if given == "ended":
            return JSONResponse({"error": without}, status_code=500)
        if left <= 0:
            return JSONResponse({"status": "running"}, status_code=202)
        await asyncio.sleep(min(pause, left))
        pause = min(pause * 1.5, LOOK_EVERY[1])


@router.api_route("/webhook/{path:path}", methods=METHODS, include_in_schema=False)
async def production_webhook(request: Request, path: str) -> Response:
    return await _answer(request, "production", path)


@router.api_route("/webhook-uat/{path:path}", methods=METHODS, include_in_schema=False)
async def uat_webhook(request: Request, path: str) -> Response:
    return await _answer(request, "uat", path)


@router.api_route("/webhook-test/{path:path}", methods=METHODS, include_in_schema=False)
async def test_webhook(request: Request, path: str) -> Response:
    """The test address: the editor's content, once, while somebody listens (plan 18)."""
    return await _answer(request, "test", path)
