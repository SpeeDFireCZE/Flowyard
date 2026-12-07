# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a custom step runs (plan 59, Task 3): the chosen operation's blocks in order, for each item.

- Each block sees the usual names of an expression ({{ json }}, steps, vars, …), `params` (the step's fields worked
  out) and `answer` (what the block before gave).
- http: method, URL, query, headers and body worked out; the URL's host must be one the step lists (else nothing is
  sent); sent through Flowyard's guarded client with the run's allowed hosts; signs in with the step's credential
  only when the block says so, as HTTP Request does (only to the credential's own hosts). Its answer:
  {status, headers, body}; an answer of 400 and above fails the step.
- script: the step's piece of JavaScript in the Code step's sandbox, with `answer`, `params` and `json`; its value is
  the next answer.
- items: an expression whose list of objects (or one object) is the items that go out.
- paginate (plan 61): the block before it again while `more` (an expression, or a script's name) gives the next page,
  at most `max` pages in all; `page` in the expressions is `start` at first, then what `more` gave; the answer is
  what `collect` took from each page, one list.
- An http block that signs in with an Akamai credential is signed with EdgeGrid, only to the credential's own host.
Without an items block, the last answer goes out as one item. No block ever sees a credential's values.

Try (plan 60): when the run's `shared` holds a list "trace", each block adds what it sent and got (or its error) to it,
its values cut to TRACE_CHARS; the secrets a block signed in with are masked there."""
from __future__ import annotations

import io
import json
import time
import uuid
from typing import Any
from urllib.parse import urlencode, urlsplit

from ..credentials.runtime import mask, secrets_of
from ..engine import StepFailed
from ..engine.expressions import ExpressionError, default_engine
from ..i18n_keys import N_
from ..net import client as http
from ..nodes import code as code_step
from ..nodes import steps as built_in
from ..nodes.base import NO_CREDENTIAL, StepContext
from ..nodes.services import edgegrid
from .format import host_fits

NOT_LISTED = N_("This step may not reach {host}: it reaches only {hosts}.")
NO_OPERATION = N_("This step has no operation {name}.")
NOT_ITEMS = N_("The items of this step must be a list of objects.")
BLOCK_FAILED = N_("A part of this step could not be worked out: {detail}")
SCRIPT_SECONDS = 5.0
NOT_ITS_OWN_HOST = N_("This credential signs only for its own host {own}, not {host}.")
EDGEGRID_HTTPS = N_("EdgeGrid signs only an https address, not {url}.")
EDGEGRID_SCHEMES = ("https",)  # its tokens and a signed request never go in clear (review of plan 61, M6)
TOO_MUCH = N_("The pages hold too much: at most {mb} MB together.")
MAX_COLLECTED = http.MAX_ANSWER_BYTES  # what paginate keeps of all its pages together (review of plan 61, M5)
TRACE_CHARS = 20_000  # a value of Try's trace at most (as text); longer ones are cut
TIMEOUT_SECONDS = 30


def _shown(value: Any, secrets: list[str]) -> Any:
    """`value` for Try's trace: its secrets masked whole first (review of plan 60, C1: a cut across a secret left a
    part of it), then itself, or its text cut to TRACE_CHARS."""
    text = json.dumps(mask(json.loads(json.dumps(value, ensure_ascii=False, default=str)), secrets), ensure_ascii=False)
    return json.loads(text) if len(text) <= TRACE_CHARS else text[:TRACE_CHARS] + " …"  # as JSON: no tuple


def _worked_out(value: Any, context: dict[str, Any]) -> Any:
    try:
        return default_engine.evaluate(value, context)
    except ExpressionError as error:
        raise StepFailed(BLOCK_FAILED, detail=str(error)) from None


def _credential(ctx: StepContext) -> Any:
    """The step's credential (an http block that signs in, a protocol block), NO_CREDENTIAL when none is chosen."""
    if not (ctx.node.get("credentials") or {}).get("auth"):
        raise StepFailed(NO_CREDENTIAL)
    return ctx.credential("auth")


def _http(step: Any, ctx: StepContext, block: dict[str, Any], context: dict[str, Any],
          entry: dict[str, Any] | None = None) -> dict[str, Any]:
    url = str(_worked_out(block["url"], context) or "").strip()
    allowed = step.data.get("allowed", {}).get("http", [])
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:  # an address that cannot be read (review, Minor 10): no host of the list
        host = ""
    if not host_fits(host, allowed):
        raise StepFailed(NOT_LISTED, host=host or url[:80], hosts=", ".join(allowed) or "-")
    method = block.get("method", "GET")
    params = built_in._pairs(_worked_out(block.get("query", []), context))
    headers = built_in._pairs(_worked_out(block.get("headers", []), context))
    body = _worked_out(block.get("body"), context) if method not in ("GET", "HEAD") else None
    secret_headers, keep, hidden, content = (), None, [], None
    if block.get("sign_in"):
        values = _credential(ctx)
        if values.kind == "akamai":
            url, params, content, hidden = _edgegrid(ctx, values, method, url, params, headers, body, host)
            secret_headers = ("Authorization",)
        else:
            secret_headers, keep, hidden = built_in._authenticate(ctx, url, headers, params)
    if entry is not None:  # what goes out, as Try shows it (the secrets masked)
        entry["sent"] = _shown({"method": method, "url": url, "query": params, "headers": headers, "body": body},
                               hidden)
    try:
        answer = http.send(method, url, params=params, headers=headers,
                           json_body=body if content is None else None, content=content,
                           timeout=built_in._timeout(TIMEOUT_SECONDS, ctx.run.deadline),
                           allowed=ctx.run.allowed_hosts, form="auto", to_file=ctx.run.save_file,
                           secret_headers=secret_headers, keep_secrets=keep,
                           only_hosts=lambda hop: host_fits(hop, allowed))  # a redirect too (review, Critical 1)
    except http.RequestFailed as failed:
        if failed.kind == "not_listed":
            raise StepFailed(NOT_LISTED, host=failed.values["host"], hosts=", ".join(allowed)) from None
        raise StepFailed(built_in.REQUEST_MESSAGES[failed.kind], **mask(failed.values, hidden)) from None
    if answer.status >= 400:
        snippet = "" if answer.body is None else str(answer.body)
        raise StepFailed(built_in.HTTP_STATUS, status=answer.status, snippet=mask(snippet, hidden)[:200])
    return {"status": answer.status, "headers": answer.headers, "body": answer.body}


def _edgegrid(ctx: StepContext, values: Any, method: str, url: str, params: list[tuple[str, str]],
              headers: list[tuple[str, str]], body: Any, host: str) -> tuple[str, list, Any, list[str]]:
    """An http block signed with Akamai EdgeGrid (plan 61), as the Akamai step signs: the URL with its query as it is
    sent, the body's bytes; only to the credential's own host (and one of its hosts). (url, [], content, secrets)."""
    if urlsplit(url).scheme.lower() not in EDGEGRID_SCHEMES:
        raise StepFailed(EDGEGRID_HTTPS, url=url[:200])
    own = str(values.get("host") or "").strip().lower().split(":")[0]
    if not own or host != own or own not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_OWN_HOST, own=own or "-", host=host)
    if params:
        url += ("&" if urlsplit(url).query else "?") + urlencode(params)
    url = http.as_sent(url)
    content = json.dumps(body).encode() if body is not None else b""
    headers[:] = [(key, given) for key, given in headers if key.lower() != "authorization"] + [(
        "Authorization", edgegrid.authorization(
            method=method, url=url, body=content, client_token=str(values.get("client_token") or ""),
            client_secret=str(values.get("client_secret") or ""), access_token=str(values.get("access_token") or ""),
            timestamp=edgegrid.timestamp(ctx.run.clock()), nonce=str(uuid.uuid4())))]
    if body is not None:
        headers.append(("Content-Type", "application/json"))
    return url, [], io.BytesIO(content) if body is not None else None, secrets_of(values)


def _script(step: Any, ctx: StepContext, name: str, context: dict[str, Any]) -> Any:
    key = f"custom-script:{name}"
    sandbox = ctx.kept.get(key)
    if sandbox is None or not sandbox.ended.alive:
        sandbox = ctx.kept[key] = code_step._Sandbox(ctx, step.data["scripts"][name],
                                                     ["answer", "params", "json", "page"], shown=False)
    seconds = max(0.1, min(SCRIPT_SECONDS, ctx.run.deadline - time.monotonic()))
    found = sandbox.call(ctx, [context["answer"], context["params"], context["json"], context.get("page")], seconds)
    return None if found is code_step.NOTHING else found


def _items(value: Any) -> list[dict[str, Any]]:
    """The objects an items block gives (one object, or a list of them)."""
    found = [value] if isinstance(value, dict) else value
    if not isinstance(found, list) or not all(isinstance(one, dict) for one in found):
        raise StepFailed(NOT_ITEMS)
    return found


def _entry(trace: Any, block: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(trace, list):
        return None
    entry = {"use": block["use"], "sent": None, "got": None, "error": None}
    trace.append(entry)
    return entry


def _failed(entry: dict[str, Any] | None, failed: StepFailed) -> None:
    if entry is not None:
        entry["error"] = {"message": failed.message, "values": dict(failed.values)}


def _run_block(step: Any, ctx: StepContext, block: dict[str, Any], context: dict[str, Any], trace: Any,
               trace_secrets: list[str]) -> Any:
    """What a block gives: the answer of one that answers (http, script, a protocol's), or the objects of an items
    block; Try's trace gets an entry."""
    entry = _entry(trace, block)
    try:
        if block["use"] == "items":
            found = _items(_worked_out(block["from"], context))
        elif block["use"] == "http":
            found = _http(step, ctx, block, context, entry)
        elif block["use"] == "script":
            found = _script(step, ctx, block["name"], context)
        else:
            from . import protocols

            found = protocols.run_block(step, ctx, block, context, entry)
    except StepFailed as failed:
        _failed(entry, failed)
        raise
    if entry is not None:
        entry["got"] = _shown(found, trace_secrets)
    return found


def _paginate(step: Any, ctx: StepContext, repeated: dict[str, Any], block: dict[str, Any], context: dict[str, Any],
              trace: Any, trace_secrets: list[str]) -> list[Any]:
    """The pages of the block before (plan 61): `collect` of each, while `more` gives a next page, `max` in all."""
    collected: list[Any] = []
    size = 0

    def take() -> None:
        nonlocal size
        found = _worked_out(block["collect"], context)
        size += len(json.dumps(found, default=str))
        if size > MAX_COLLECTED:
            raise StepFailed(TOO_MUCH, mb=max(1, MAX_COLLECTED // 2**20))
        if isinstance(found, list):
            collected.extend(found)
        elif found is not None:
            collected.append(found)

    take()
    for _page in range(1, block["max"]):
        more = block["more"]
        following = _script(step, ctx, more, context) if more in step.data.get("scripts", {}) \
            else _worked_out(more, context)
        if following is None or following is False or following == "" or following == []:
            break
        context["page"] = following
        context["answer"] = _run_block(step, ctx, repeated, context, trace, trace_secrets)
        take()
    return collected


def run_item(step: Any, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
    operations = {one["name"]: one for one in step.data["operations"]}
    name = ctx.param("operation", index) if len(operations) > 1 else step.data["operations"][0]["name"]
    operation = operations.get(name)
    if operation is None:
        raise StepFailed(NO_OPERATION, name=str(name)[:80])
    # The file's own expressions see the item, the step's fields and the answer, never the other steps' data or the
    # project's variables (review of plans 55-59, Minor 13): a stranger's step reads only what it is given. The fields
    # themselves are the workflow author's, worked out as any step's.
    whole = ctx.expression_context(index)
    context = {"json": whole["json"], "index": index, "now": whole["now"], "answer": None, "page": None,
               "params": {param["name"]: ctx.param(param["name"], index) for param in step.params
                          if param["name"] != "operation"}}
    out = None
    trace = ctx.run.shared.get("trace") if isinstance(getattr(ctx.run, "shared", None), dict) else None
    trace_secrets = ctx.run.shared.get("trace_secrets", []) if isinstance(trace, list) else []  # Try's credential's
    blocks = operation["blocks"]
    for at, block in enumerate(blocks):
        if at + 1 < len(blocks) and blocks[at + 1]["use"] == "paginate":
            # the first page of each paginate, before the block it repeats runs; worked out as the other keys
            context["page"] = _worked_out(blocks[at + 1].get("start"), context)
        if block["use"] == "items":
            out = [{"json": one} for one in _run_block(step, ctx, block, context, trace, trace_secrets)]
        elif block["use"] == "paginate":
            context["answer"] = _paginate(step, ctx, blocks[at - 1], block, context, trace, trace_secrets)
        else:
            context["answer"] = _run_block(step, ctx, block, context, trace, trace_secrets)
    if out is not None:
        return out
    answer = context["answer"]
    return [{"json": answer if isinstance(answer, dict) else {"value": answer}}]
