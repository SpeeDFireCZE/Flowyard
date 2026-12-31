# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a custom step runs (plan 59, Task 3): the chosen operation's blocks in order, for each item.

- An expression of a block sees `json` (the item), `index`, `now`, `params` (the step's fields worked out), `answer` (what
  the block before gave) and `page`; never the other steps' data or the project's variables.
- http: method, URL, query, headers and body worked out; the URL's host must be one the step lists (else nothing is
  sent); sent through Flowyard's guarded client with the run's allowed hosts; signs in with the step's credential
  only when the block says so, as HTTP Request does (only to the credential's own hosts). Its answer:
  {status, headers, body}, a file as the body as file_data() gives it; an answer of 400 and above fails the step.
- script: the step's piece of JavaScript in the Code step's sandbox, with `answer`, `params` and `json`; its value is
  the next answer.
- items: an expression whose list of objects (or one object) is the items that go out.
- paginate (plan 61): the block before it again while `more` (an expression, or a script's name) gives the next page,
  at most `max` pages in all (the step's console says when there are more); `page` in the expressions is `start` at
  first, then what `more` gave; the answer is what `collect` took from each page, one list.
- An http block that signs in with an Akamai credential is signed with EdgeGrid, only to the credential's own host.
Without an items block, the last answer goes out as one item. No block ever sees a credential's values.

Try (plan 60): when the run's `shared` holds a list "trace", each block adds what it sent and got (or its error) to it,
its values cut to TRACE_CHARS; the secrets a block signed in with are masked there."""
from __future__ import annotations

import base64
import json
import time
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit

from ..credentials.runtime import mask, request_failed, secrets_of
from ..engine import StepFailed
from ..engine.alike import trimmed
from ..engine.explained import Explained
from ..engine.expressions import ExpressionError, default_engine
from ..i18n_keys import N_
from ..masking import cut
from ..net import client as http
from ..net.hosts import host_allowed, host_of
from ..nodes import code as code_step
from ..nodes.base import NO_CREDENTIAL, StepContext
from ..nodes.services import edgegrid
from ..nodes.steps import HTTP_STATUS, authenticate
from ..nodes.values import pairs, text

NOT_LISTED = N_("This step may not reach {host}: it reaches only {hosts}.")
# {{ params.zone }} in an address may be "../../user": another place of the service, with the step's credential
CLIMBS = N_("The address {url} holds “..”, which leads to another place of the service.")
NO_OPERATION = N_("This step has no operation {name}.")
NOT_ITEMS = N_("The items of this step must be a list of objects.")
BLOCK_FAILED = N_("A part of this step could not be worked out: {detail}")
BLOCK_EXPLAINED = N_("A part of this step could not be worked out, the expression {source}: {why_said}")
SCRIPT_SECONDS = 5.0
NOT_ITS_OWN_HOST = N_("This credential signs only for its own host {own}, not {host}.")
EDGEGRID_HTTPS = N_("EdgeGrid signs only an https address, not {url}.")
EDGEGRID_SCHEMES = ("https",)  # its tokens and a signed request never go in clear (review of plan 61, M6)
TOO_MUCH = N_("The pages hold too much: at most {mb} MB together.")
MORE_PAGES = N_("Only the first {count} pages were read; there are more.")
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
    except Explained as error:
        raise StepFailed(BLOCK_EXPLAINED, **error.said()) from None
    except ExpressionError as error:
        raise StepFailed(BLOCK_FAILED, detail=error.detail) from None


def file_data(name: str, data: bytes) -> dict[str, Any]:
    """A file as a block's answer: its text, or base64 when it is no UTF-8."""
    found = {"name": name, "size": len(data)}
    try:
        return {**found, "text": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {**found, "base64": base64.b64encode(data).decode()}


def _file(stream: Any, name: str, _kind: str) -> dict[str, Any]:
    """An http block's answer that is neither JSON nor text: with a step's own files it was lost, `body` was null."""
    data = stream.read(http.MAX_ANSWER_BYTES + 1)
    if len(data) > http.MAX_ANSWER_BYTES:
        raise http.RequestFailed("too_big", mb=http.MAX_ANSWER_BYTES // 2**20)
    return file_data(name, data)


def _credential(ctx: StepContext) -> Any:
    """The step's credential (an http block that signs in, a protocol block), NO_CREDENTIAL when none is chosen."""
    if not (ctx.node.get("credentials") or {}).get("auth"):
        raise StepFailed(NO_CREDENTIAL)
    return ctx.credential("auth")


def _http(step: Any, ctx: StepContext, block: dict[str, Any], context: dict[str, Any],
          entry: dict[str, Any] | None) -> dict[str, Any]:
    url = str(_worked_out(block["url"], context) or "").strip()
    allowed, host = step.data.get("allowed", {}).get("http", []), host_of(url)
    if not host_allowed(host, allowed):
        raise StepFailed(NOT_LISTED, host=host or url, hosts=", ".join(allowed) or "-")
    if any(unquote(part) in (".", "..") for part in urlsplit(url).path.split("/")):
        raise StepFailed(CLIMBS, url=url)
    method = block.get("method", "GET")
    params, headers = (pairs(_worked_out(block.get(name, []), context)) for name in ("query", "headers"))
    # as the guide has said from the first: files made by an AI hold a body everywhere, and servers refuse a GET with one
    body = _worked_out(block.get("body"), context) if method not in ("GET", "HEAD") else None
    secret_headers, keep, hidden, content = (), None, [], None
    if block.get("sign_in"):
        values = _credential(ctx)
        if values.kind == "akamai":
            url, headers, content = _edgegrid(ctx, values, method, url, params, headers, body, host)
            params, secret_headers, hidden = [], ("Authorization",), secrets_of(values)
        else:
            secret_headers, keep, hidden = authenticate(ctx, url, headers, params)
    if entry is not None:  # what goes out, as Try shows it (the secrets masked)
        entry["sent"] = _shown({"method": method, "url": url, "query": params, "headers": headers, "body": body},
                               hidden)
    try:
        answer = ctx.call(method, url, seconds=TIMEOUT_SECONDS, hidden=hidden, params=params, headers=headers,
                          json_body=body if content is None else None, content=content, secret_headers=secret_headers,
                          keep_secrets=keep, to_file=_file,
                          only_hosts=lambda hop: host_allowed(hop, allowed))  # a redirect too
    except StepFailed as failed:
        if failed.message == http.MESSAGES["not_listed"]:
            raise StepFailed(NOT_LISTED, host=failed.values["host"], hosts=", ".join(allowed)) from None
        raise
    if answer.status >= 400:
        raise StepFailed(HTTP_STATUS, status=answer.status, snippet=cut(mask(text(answer.body), hidden), 200))
    said = trimmed(answer.body) if answer.is_text else answer.body  # as HTTP Request gives it
    return {"status": answer.status, "headers": answer.headers, "body": said if answer.file is None else answer.file}


def _edgegrid(ctx: StepContext, values: Any, method: str, url: str, params: list[tuple[str, str]],
              headers: list[tuple[str, str]], body: Any, host: str) -> tuple[str, list[tuple[str, str]], Any]:
    """An http block signed with Akamai EdgeGrid (plan 61), as the Akamai step signs: the URL with its query as it is
    sent, the body's bytes; only to the credential's own host (and one of its hosts). (url, headers, content)."""
    if urlsplit(url).scheme.lower() not in EDGEGRID_SCHEMES:
        raise StepFailed(EDGEGRID_HTTPS, url=url)
    own = str(values.get("host") or "").strip().lower().split(":")[0]
    if not own or host != own or own not in [one.lower() for one in values.hosts]:
        raise StepFailed(NOT_ITS_OWN_HOST, own=own or "-", host=host)
    if params:
        url += ("&" if urlsplit(url).query else "?") + urlencode(params)
    try:
        url = http.as_sent(url)
    except http.RequestFailed as failed:
        raise request_failed(failed, secrets_of(values)) from None
    signed, content = edgegrid.signed_call(values, method, url, body, ctx.run.clock())
    return url, [*(one for one in headers if one[0].lower() != "authorization"), *signed], content


def _script(step: Any, ctx: StepContext, name: str, context: dict[str, Any]) -> Any:
    key = f"custom-script:{name}"
    sandbox = code_step.sandbox(ctx, key, step.data["scripts"][name], ["answer", "params", "json", "page"], shown=False)
    seconds = max(0.1, min(SCRIPT_SECONDS, ctx.run.deadline - time.monotonic()))
    found = sandbox.call(ctx, [context["answer"], context["params"], context["json"], context.get("page")], seconds)
    return None if found is code_step.NOTHING else found


def _items(value: Any) -> list[dict[str, Any]]:
    """The objects an items block gives (one object, or a list of them)."""
    found = [value] if isinstance(value, dict) else value
    if not isinstance(found, list) or not all(isinstance(one, dict) for one in found):
        raise StepFailed(NOT_ITEMS)
    return found


def _entry(ctx: StepContext, block: dict[str, Any]) -> dict[str, Any] | None:
    """The block's entry in Try's trace; None in a run, which has none."""
    trace = ctx.run.shared.get("trace")
    if trace is None:
        return None
    entry = {"use": block["use"], "sent": None, "got": None, "error": None}
    trace.append(entry)
    return entry


def _run_block(step: Any, ctx: StepContext, block: dict[str, Any], context: dict[str, Any]) -> Any:
    """What a block gives: the answer of one that answers (http, script, a protocol's), or the objects of an items
    block; Try's trace gets an entry."""
    entry = _entry(ctx, block)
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
        if entry is not None:
            entry["error"] = {"message": failed.message, "values": dict(failed.values)}
        raise
    if entry is not None:
        entry["got"] = _shown(found, ctx.run.shared["trace_secrets"])  # the credential's
    return found


def _paginate(step: Any, ctx: StepContext, repeated: dict[str, Any], block: dict[str, Any],
              context: dict[str, Any]) -> list[Any]:
    """The pages of the block before (plan 61): `collect` of each, while `more` gives a next page, `max` in all."""
    more, pages = block["more"], [context["page"]]
    collected: list[Any] = []
    size, last, again = 0, None, False
    while True:
        found = _worked_out(block["collect"], context)
        page = context["answer"].get("body") if repeated["use"] == "http" else context["answer"]
        if again and page == last:  # the same page asked for once more is the same: an API that knows no end of them
            return collected
        last = page
        size += len(json.dumps(found, default=str))
        if size > MAX_COLLECTED:
            raise StepFailed(TOO_MUCH, mb=max(1, MAX_COLLECTED // 2**20))
        if isinstance(found, list):
            collected.extend(found)
        elif found is not None:
            collected.append(found)
        following = _script(step, ctx, more, context) if more in step.data.get("scripts", {}) \
            else _worked_out(more, context)
        if following is None or following is False or following in ("", []):
            return collected
        if len(pages) >= block["max"]:
            ctx.say(MORE_PAGES, count=len(pages))
            return collected
        again = following is not True and following in pages  # yes is no page; a cursor may stay and give another page
        pages.append(following)
        context["page"] = following
        context["answer"] = _run_block(step, ctx, repeated, context)


def _is_of(param: dict[str, Any], operation: str) -> bool:
    """Whether the window shows the field for the operation: another one's is not worked out, and fails nothing."""
    return operation in (param.get("shown_when") or {}).get("operation", (operation,))


def run_item(step: Any, ctx: StepContext, index: int) -> Any:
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
               "params": {param["name"]: ctx.param(param["name"], index) if _is_of(param, name) else step.default(param["name"])
                          for param in step.params if param["name"] != "operation"}}
    out = None
    blocks = operation["blocks"]
    for at, block in enumerate(blocks):
        if at + 1 < len(blocks) and blocks[at + 1]["use"] == "paginate":
            # the first page of each paginate, before the block it repeats runs; worked out as the other keys
            context["page"] = _worked_out(blocks[at + 1].get("start"), context)
        if block["use"] == "items":
            out = [{"json": one} for one in _run_block(step, ctx, block, context)]
        elif block["use"] == "paginate":
            context["answer"] = _paginate(step, ctx, blocks[at - 1], block, context)
        else:
            context["answer"] = _run_block(step, ctx, block, context)
    if out is not None:
        return out
    answer = context["answer"]
    return [{"json": answer if isinstance(answer, dict) else {"value": answer}}]
