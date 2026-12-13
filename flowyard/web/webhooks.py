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
is out of the trash and its environment still on with the version the call found (else 404, as
before the call). The answer is 202 at once, or after the last step (the step's Answer) the first
item of the last step that ran, waiting at most WAIT_SECONDS by the clock. These addresses need no
session, no CSRF and no X-Flowyard, read no cookie and set none (web/__init__.py lets them through)."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import tempfile
import time
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .. import authors, instance_settings, webhook_auth
from ..files import FileTooLarge, RunFilesFull
from ..models import Execution, ExecutionStep, WebhookPath, WebhookTest, Workflow
from ..nodes import respond as respond_step
from ..nodes.services import jira_trigger
from ..runs import jira_hooks, webhook_tests, webhook_tokens
from ..runs.start import QueueFull, WorkflowGone, queue_run
from . import webhook_misses
from .base import client_ip

log = logging.getLogger(__name__)
HOOK_TYPES = ("webhookTrigger", "jiraTrigger")  # the steps a webhook's address starts (Jira: event, plan 70)
# Jira's calls (plan 70): the step's token in the query; Jira Cloud's signature, when there, by the same token
JIRA_SIGNATURE = {"signature_header": "X-Hub-Signature", "signature_algorithm": "sha256",
                  "signature_encoding": "hex", "signature_prefix": "sha256="}

router = APIRouter()

PREFIXES = ("/webhook/", "/webhook-uat/", "/webhook-test/")
METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
MAX_BODY = 2 * 2**20  # a body that is no form with files
WAIT_SECONDS = 60.0  # an answer after the last step waits at most this
LOOK_EVERY = (0.1, 1.0)  # the wait looks at the run first this often, then less often, up to this
DROPPED = {"authorization", "proxy-authorization", "cookie"}
TEXT_TYPES = ("text/", "application/xml")


class _TooLarge(Exception):
    pass


class _NoJson(ValueError):
    pass


def _no_constant(name: str) -> Any:
    raise _NoJson(name)  # NaN and Infinity are no JSON; PostgreSQL refuses to store them (review, M10)


class _FormParser(MultiPartParser):
    """starlette's parser of a multipart form that counts its text fields together: past MAX_BODY,
    _TooLarge (review of plan 13, C1). It reads `_current_part` of starlette's parser, which
    test_a_form_is_capped_by_a_file_and_its_text_fields_by_the_body_cap pins."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields_seen = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is None:
            self.fields_seen += end - start
            if self.fields_seen > MAX_BODY:
                raise _TooLarge()
        super().on_part_data(data, start, end)


# Why a call ran nothing, said in the log (plan 75; webhook_misses): the keys _find gives instead of what answers
MISSED = {"no_path": "no workflow holds this path", "trash": "its workflow is in the trash",
          "off": "its environment is off", "not_listening": "nobody listens on it",
          "method": "another method than its step's"}


def _refused(code: int, error: str, why: str, headers: dict[str, str] | None = None) -> JSONResponse:
    answer = JSONResponse({"error": error}, status_code=code, headers=headers)
    answer.flowyard_why = why  # type: ignore[attr-defined] - read by _answer, which logs it
    return answer


def _not_found(why: str) -> JSONResponse:
    return _refused(404, "not_found", why)


def _path(value: str) -> str:
    """A webhook's path as it is stored and matched."""
    return value.strip().strip("/").lower()


def _find_test(database: Any, path: str, method: str) -> dict[str, Any] | str | None:
    """The listener a call of the test address answers to (its editor's content and step)."""
    with database.session() as db:
        row = webhook_tests.take(db, path, method)
        if not isinstance(row, WebhookTest):
            return row or "not_listening"
        hook = next((node for node in row.definition.get("nodes", []) if node.get("id") == row.node_id), None)
        if hook is None:
            return "not_listening"
        return {"workflow_id": row.workflow_id, "hook": hook, "definition": row.definition, "number": row.version_number,
                "node_id": row.node_id,
                "respond": (hook.get("params") or {}).get("respond") or "immediately",
                "file_max": instance_settings.file_max_bytes(db), "files_max": instance_settings.run_files_max_bytes(db),
                "test": row.id, "path": path, "method": method, "stop_at": row.stop_at, "stop_before": row.stop_before,
                "saved_by": row.user_id}  # whose rights read the caller's credential (plan 40)


def _find(database: Any, environment: str, path: str, method: str) -> dict[str, Any] | str:
    """The workflow, version and step that answer the call; else why not, a key of MISSED ("method" when only the
    method differs)."""
    if environment == "test":
        return _find_test(database, path, method)
    with database.session() as db:
        held = db.scalar(select(WebhookPath).where(WebhookPath.environment == environment, WebhookPath.kind == "webhook",
                                                   WebhookPath.path == path))
        workflow = db.get(Workflow, held.workflow_id) if held else None
        if workflow is None or workflow.deleted_at is not None:
            return "trash" if workflow is not None else "no_path"
        on, version = (workflow.production_active, workflow.production_version) if environment == "production" \
            else (workflow.uat_active, workflow.uat_version)
        if not on or version is None:
            return "off"
        hook = next((node for node in version.definition.get("nodes", [])
                     if node.get("id") == held.node_id and node.get("type") in HOOK_TYPES), None)
        if hook is None:
            return "no_path"
        params = hook.get("params") or {}
        if str(params.get("method") or "POST").upper() != method:
            return "method"
        return {"workflow_id": workflow.id, "hook": hook, "definition": version.definition, "number": version.number,
                "node_id": held.node_id, "saved_by": version.saved_by,
                "respond": params.get("respond") or "immediately", "file_max": instance_settings.file_max_bytes(db),
                "files_max": instance_settings.run_files_max_bytes(db)}


def _authorized(request: Request, found: dict[str, Any], environment: str, raw: Any = None) -> bool:
    """Whether the caller proved itself as the step wants (plan 40): a token (plan 28) for the address called, the
    user and password of a credential, or the HMAC of the raw body; a refused test call leaves the listener listening
    (its run is never queued)."""
    if _is_jira(found):
        return _jira_authorized(request, found, environment, raw)
    params = found["hook"].get("params") or {}
    method = webhook_auth.method_of(params)
    if method == "none":
        return True
    if method in webhook_auth.SLOTS:
        values = _saved_by_values(request, found, environment, webhook_auth.credential_of(found["hook"]))
        allowed = values is not None and (
            webhook_auth.basic_ok(values, request.headers.get("authorization")) if method == "basic"
            else webhook_auth.signature_ok(values, params, request.headers, b"" if raw is None else raw))
        if not allowed:
            log.debug("a call of a webhook of workflow %s did not prove itself", found["workflow_id"])
        return allowed
    with request.app.state.database.session() as db:
        allowed = webhook_tokens.matches(db, request.app.state.secret_box, found["workflow_id"], found["node_id"],
                                         environment, request.headers.get("authorization"))
    if not allowed:
        log.debug("a call of a webhook of workflow %s came without its token", found["workflow_id"])  # never floods
    return allowed


def _is_jira(found: dict[str, Any]) -> bool:
    """Whether the address called is a Jira: event step's (plan 70), not a Webhook's."""
    return found["hook"].get("type") == "jiraTrigger"


def _jira_authorized(request: Request, found: dict[str, Any], environment: str, raw: Any) -> bool:
    """A Jira: event's call (plan 70): the step's token in the query; where Flowyard registered it through Jira Cloud,
    Jira's signature by the registration's own secret (never the token, which logs and Jira's settings show: review
    of plans 69-73), required once a signed call came. A step set up by hand has no secret to check a signature by."""
    given = request.query_params.get("token") or ""
    workflow_id, node_id = found["workflow_id"], found["node_id"]
    with request.app.state.database.session() as db:
        allowed = webhook_tokens.matches_token(db, request.app.state.secret_box, workflow_id, node_id, environment,
                                               given)
        secret, required = jira_hooks.signing(db, request.app.state.secret_box, workflow_id, node_id, environment)
        if allowed and secret and request.headers.get(JIRA_SIGNATURE["signature_header"]):
            allowed = webhook_auth.signature_ok({"secret": secret}, JIRA_SIGNATURE, request.headers,
                                                b"" if raw is None else raw)
            if allowed and not required:  # Jira signs: from now on an unsigned call is refused
                jira_hooks.signature_came(db, workflow_id, node_id, environment)
                db.commit()
        elif allowed:
            allowed = not required
    if not allowed:
        log.debug("a call of Jira for workflow %s did not prove itself", workflow_id)
    return allowed


def _saved_by_values(request: Request, found: dict[str, Any], environment: str, chosen: Any) -> Any:
    """The values of the credential `chosen` (the one the caller proves itself with, or a form's Turnstile key; plans
    40, 44), read with the rights of who saved the version (or started the test listener), as a run would; None when
    it cannot be read."""
    from ..credentials import runtime
    from ..engine import StepFailed

    with request.app.state.database.session() as db:
        # a test listener's own rights; else the version's author, also turned off or deleted since (plan 82)
        number = None if found.get("test") is not None else found.get("number")
        person = authors.of_kept(db, found["workflow_id"], number, found.get("saved_by"))
        if person is None:
            return None
        try:
            return runtime.values_for(db, request.app.state.secret_box, person,
                                      "production" if environment == "production" else "uat",
                                      chosen, found["workflow_id"], for_run=True)
        except StepFailed:
            return None


REPLAYED = 2**18  # the piece of a kept body given again at a time


async def _raw_body(request: Request, cap: int) -> tuple[Any, Request]:
    """The body as it came (a signature is of these bytes; plan 40), at most `cap`, kept in a file that is in memory
    only up to MAX_BODY (audit of 5. 12., execution I2: a caller who had proved nothing yet made Flowyard hold a
    hundred megabytes, twice), and a request that gives it again for the body's reading. The caller closes the file."""
    kept = tempfile.SpooledTemporaryFile(max_size=MAX_BODY)  # noqa: SIM115 - closed by the caller
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > cap:
                raise _TooLarge()
            if getattr(kept, "_rolled", True) or size > MAX_BODY:  # on disk (or about to be): off the event loop
                await run_in_threadpool(kept.write, chunk)
            else:
                kept.write(chunk)
    except BaseException:
        kept.close()
        raise
    given = 0

    def piece(start: int) -> bytes:
        kept.seek(start)
        return kept.read(REPLAYED)

    async def again() -> dict[str, Any]:
        nonlocal given
        data = await run_in_threadpool(piece, given) if given < size else b""
        given += len(data)
        return {"type": "http.request", "body": data, "more_body": given < size}

    return kept, Request(request.scope, again)


def _limited(receive: Any, cap: int) -> Any:
    """The request's receive, counting the body's bytes: _TooLarge past `cap`."""
    seen = 0

    async def counted() -> Any:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > cap:
                raise _TooLarge()
        return message

    return counted


def _add_value(values: dict[str, Any], name: str, value: Any) -> None:
    """A name given once holds its value, a name given more often the list of them."""
    if name not in values:
        values[name] = value
    elif isinstance(values[name], list):
        values[name] = [*values[name], value]
    else:
        values[name] = [values[name], value]


def _query(request: Request) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, value in request.query_params.multi_items():
        _add_value(found, name, value)
    return found


async def _body(request: Request, found: dict[str, Any]) -> tuple[Any, list[tuple[str, str, str, Any]]]:
    """The body as data and the files of the call (field, file name, type, readable)."""
    kind = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if kind in ("multipart/form-data", "application/x-www-form-urlencoded"):
        if kind == "multipart/form-data":
            limited = Request(request.scope, _limited(request.receive, found["file_max"] + MAX_BODY))
            form = await _FormParser(limited.headers, limited.stream(), max_files=100, max_fields=1000,
                                     max_part_size=MAX_BODY).parse()
        else:
            form = await Request(request.scope, _limited(request.receive, MAX_BODY)).form(max_fields=1000)
        data: dict[str, Any] = {}
        files = []
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                files.append((name, value.filename or name, value.content_type or "application/octet-stream",
                              value.file))
            else:
                _add_value(data, name, value)
        return data, files
    raw = b""
    async for chunk in Request(request.scope, _limited(request.receive, MAX_BODY)).stream():
        raw += chunk
    if not raw:
        return {}, []
    if kind == "application/json" or kind.endswith("+json"):
        return json.loads(raw, parse_constant=_no_constant), []  # ValueError, RecursionError: answered 400
    if kind.startswith(TEXT_TYPES) or not kind:
        return raw.decode("utf-8", errors="replace"), []
    return None, [("body", "body", kind, io.BytesIO(raw))]


def _queue(request: Request, found: dict[str, Any], environment: str, item: dict[str, Any],
           files: list[tuple[str, str, str, Any]]) -> int:
    """The run of the call with its files, in one transaction: a refusal leaves no run behind, and no
    file (removed while the transaction still holds the run's id)."""
    database, store = request.app.state.database, request.app.state.files
    with database.session() as db:
        workflow = db.get(Workflow, found["workflow_id"])
        if "test" in found:  # the listener, again and locked: one call runs it once
            row = webhook_tests.take(db, found["path"], found["method"], found.get("kind", "webhook"))
            if not isinstance(row, WebhookTest) or row.id != found["test"]:
                raise WorkflowGone()
            execution = queue_run(db, workflow, environment="uat", start_node=found["hook"],
                                  definition=found["definition"], version_number=found["number"], items=[item],
                                  triggered_by=row.user_id, stop_at=found.get("stop_at"),
                                  debug=found.get("stop_at") is not None,  # a call run to a step (plan 26)
                                  stop_before=bool(found.get("stop_before")))
            row.execution_id = execution.id
        else:
            execution = queue_run(db, workflow, environment=environment, start_node=found["hook"],
                                  definition=found["definition"], version_number=found["number"], items=[item],
                                  while_on=True, triggered_by=found.get("triggered_by"))  # a form's user (plan 29)
        left, binary = found["files_max"], {}
        try:
            for name, file_name, kind, readable in files:
                ref = store.put(db, readable, execution_id=execution.id, name=file_name, mime=kind,
                                max_bytes=found["file_max"], run_left=left)
                left -= ref.size
                binary[name] = ref.to_json()
        except BaseException:
            store.forget(execution.id)
            raise
        if binary:
            execution.start_items = [{**item, "binary": binary}]
        return execution.id


def _ended(database: Any, execution_id: int) -> tuple[str, Any] | None:
    """(status, the first item of the last step that ran) once the run ended; None while it goes on.
    A step that got nothing (a branch that did not run) is skipped with no items: it is not the last
    one that ran (review of plan 13, I3); a turned-off step that gave its input on is."""
    with database.session() as db:
        execution = db.get(Execution, execution_id)
        if execution is None or execution.status in ("queued", "running"):
            return None
        for step_id, status in db.execute(select(ExecutionStep.id, ExecutionStep.status)
                                          .where(ExecutionStep.execution_id == execution_id)
                                          .order_by(ExecutionStep.position.desc())).all():
            outputs = db.scalar(select(ExecutionStep.outputs).where(ExecutionStep.id == step_id)) or {}
            given = [items for items in outputs.values() if items]
            if status != "skipped" or given:
                return execution.status, given[0][0].get("json", {}) if given else {}
        return execution.status, {}


# Every answer of a webhook address is sandboxed: an answer of Respond to webhook may say it is HTML or
# JavaScript, and it must run nothing in Flowyard's origin (review of plan 18, C1; as the run files).
SANDBOX = {"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"}


async def _answer(request: Request, environment: str, path: str) -> Response:
    answer = await _answered_call(request, environment, path)
    answer.headers.update(SANDBOX)
    why = getattr(answer, "flowyard_why", None)
    if why:  # a call that ran nothing, in the log (plan 75)
        webhook_misses.of(request.app.state).note(
            environment, _path(path), request.method, answer.status_code, why, client_ip(request), time.monotonic(),
            known=why not in (MISSED["no_path"], MISSED["not_listening"]))  # a scan's lines apart (security review, M6)
    return answer


async def _answered_call(request: Request, environment: str, path: str) -> Response:
    found = await run_in_threadpool(_find, request.app.state.database, environment, _path(path), request.method)
    if found == "method":
        return _refused(405, "method_not_allowed", MISSED["method"])
    if isinstance(found, str):
        return _not_found(MISSED[found])
    method = "jira" if _is_jira(found) else webhook_auth.method_of(found["hook"].get("params"))
    cap = None  # how much of the body is read before the check, which needs it
    if method == "jira":  # Jira Cloud signs the body
        cap = MAX_BODY
    elif method == "hmac":
        if not request.headers.get(webhook_auth.signature_header(found["hook"].get("params") or {})):
            return _refused(401, "unauthorized", "no signature")  # no signature: its body is not read
        multipart = request.headers.get("content-type", "").lower().startswith("multipart/form-data")
        # before the check, a body that is no form with files is read up to MAX_BODY only (review of the night, I2)
        cap = found["file_max"] + MAX_BODY if multipart else MAX_BODY
    raw = None
    if cap is not None:
        try:
            raw, request = await _raw_body(request, cap)
        except _TooLarge:
            return _refused(413, "too_large", "its body is too large")
    try:
        return await _checked_call(request, environment, path, found, method, raw)
    finally:
        if raw is not None:
            raw.close()


async def _checked_call(request: Request, environment: str, path: str, found: dict[str, Any], method: str,
                        raw: Any) -> Response:
    """The call once its body is at hand: the proof, the body, the run, the answer."""
    if not await run_in_threadpool(_authorized, request, found, environment, raw):
        challenge = {"token": "Bearer", "basic": 'Basic realm="Flowyard"'}.get(method)
        return _refused(401, "unauthorized", "the caller did not prove itself",
                        {"WWW-Authenticate": challenge} if challenge else None)
    try:
        body, files = await _body(request, found)
    except _TooLarge:
        return _refused(413, "too_large", "its body is too large")
    except MultiPartException:
        return _refused(400, "the form is not valid", "its form is not valid")
    except (ValueError, RecursionError):
        return _refused(400, "the body is no JSON", "its body is no JSON")
    if _is_jira(found):  # Jira's event; never the query, which holds the token
        item = jira_trigger.item_of(body)
    else:
        item = {"json": {"body": body, "query": _query(request),
                         "headers": {name: value for name, value in request.headers.items() if name not in DROPPED},
                         "method": request.method, "path": _path(path),
                         # the address it came to, as it came: a public one or a cluster's own (the owner, 11. 12.);
                         # the token is in a header, never in it
                         "url": str(request.url)}}
    try:
        execution_id = await run_in_threadpool(_queue, request, found, environment, item, files)
    except WorkflowGone:  # to the trash or switched off while the call came in
        return _not_found("its workflow went to the trash or was turned off meanwhile")
    except QueueFull:
        return _refused(429, "too_many_runs", "too many of its runs are waiting")
    except (FileTooLarge, RunFilesFull):
        return _refused(413, "too_large", "its files are too large")
    finally:
        for *_, readable in files:  # the upload's temporary files, now copied (review, M7)
            readable.close()
    request.app.state.workers.wake()
    if found["respond"] == "respond_step":
        return await _wait_for_end(request, execution_id, answer=True)
    if found["respond"] != "after_last":
        return JSONResponse({"status": "accepted"}, status_code=202)
    return await _wait_for_end(request, execution_id)


def _answered(database: Any, execution_id: int) -> dict[str, Any] | str | None:
    """The answer of the run's Respond to webhook (plan 18); "ended" when it ended without one, "stopped"
    when it was a run to a step that ended without one (it stopped before the answer; plan 19)."""
    with database.session() as db:
        execution = db.get(Execution, execution_id)
        if execution is None:
            return "ended"
        if execution.response is not None:  # given to the call, then not kept (review of plan 18, M12)
            given = execution.response
            execution.response = None
            return given
        if execution.status in ("queued", "running"):
            return None
        if execution.status == "waiting":
            return "waiting"
        return "stopped" if execution.stop_at is not None else "ended"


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


async def _wait_for_end(request: Request, execution_id: int, *, answer: bool = False) -> Response:
    """The answer after the last step, or (`answer`) of Respond to webhook: the run is looked at every
    LOOK_EVERY[0] seconds, then less often, until WAIT_SECONDS by the clock (review of plan 13, M7: the
    pool of threads is shared)."""
    deadline, pause = time.monotonic() + WAIT_SECONDS, LOOK_EVERY[0]
    while answer:
        given = await run_in_threadpool(_answered, request.app.state.database, execution_id)
        if isinstance(given, dict):
            return _answer_of(given)
        if given == "waiting":  # for an approval (plan 35): the call learns so, the run goes on later
            return JSONResponse({"status": "waiting"}, status_code=202)
        if given == "ended":
            return JSONResponse({"error": "no_answer"}, status_code=500)
        if given == "stopped":  # what the last step gave, as After the last step answers (review of plan 19)
            break
        left = deadline - time.monotonic()
        if left <= 0:
            return JSONResponse({"status": "running"}, status_code=202)
        await asyncio.sleep(min(pause, left))
        pause = min(pause * 1.5, LOOK_EVERY[1])
    while True:
        ended = await run_in_threadpool(_ended, request.app.state.database, execution_id)
        if ended is not None:
            status, first = ended
            if status == "success":
                return JSONResponse(first, status_code=200)
            if status == "waiting":  # for an approval (plan 35)
                return JSONResponse({"status": "waiting"}, status_code=202)
            return JSONResponse({"error": "the workflow failed"}, status_code=500)
        left = deadline - time.monotonic()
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
