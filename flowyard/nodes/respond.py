# SPDX-License-Identifier: AGPL-3.0-or-later
"""Respond to webhook (spec 2026-11-29-flowyard-more-steps-design.md; design 0.1): gives the call of a
Webhook step whose Answer is "When Respond to webhook answers" its code, body and headers, as soon as
the step runs (RunContext.respond; the worker keeps the first answer of a run). In any other run it
passes its items on. Designed for Flowyard (clean room)."""
from __future__ import annotations

import json
import re
from typing import Any

from ..engine import StepFailed
from ..engine.items import size_of
from ..i18n_keys import N_
from ..webhook_auth import HEADER_NAME
from ..whole_numbers import is_number
from .base import NodeType, StepContext
from .values import pairs, text

BAD_CODE = N_("The answer's code is 200 to 599.")
TOO_BIG = N_("The answer is larger than 1 MB.")
MAX_ANSWER = 2**20
MAX_LAST_ITEM = 10 * 2**20  # an answer after the last step, kept until the call takes it
# Headers the answer may not set: the framing of the answer, Flowyard's own security headers, and (audit of 5. 12.,
# execution I1) every header that reaches beyond this one answer: what a browser remembers for the whole origin
# (reports of later requests with their addresses, client hints, other services, a service worker's scope), what
# makes it load or go elsewhere without the author's Location, and what a proxy in front of Flowyard acts on.
FORBIDDEN = frozenset({"content-length", "transfer-encoding", "connection", "set-cookie", "clear-site-data",
                       "content-security-policy", "content-security-policy-report-only",
                       "strict-transport-security", "x-frame-options", "x-content-type-options", "referrer-policy",
                       "permissions-policy", "feature-policy", "document-policy",
                       "upgrade", "trailer", "te", "keep-alive",
                       "nel", "report-to", "reporting-endpoints", "alt-svc", "accept-ch", "critical-ch",
                       "origin-agent-cluster", "service-worker-allowed", "public-key-pins",
                       "public-key-pins-report-only", "expect-ct", "speculation-rules", "supports-loading-mode",
                       "link", "refresh", "sourcemap", "x-sourcemap", "x-sendfile"})
FORBIDDEN_PREFIXES = ("cross-origin-", "sec-", "proxy-", "x-accel-", "x-lighttpd-")
# A kind of content a browser runs as code of Flowyard's own origin (the pages allow scripts from 'self')
RUNS_AS_CODE = re.compile(r"script|wasm", re.IGNORECASE)


def _sendable(value: str) -> bool:
    """Whether a server can send the value of a header: Latin-1, no control character but tab (review
    of plan 18, I3: the call would get no answer at all)."""
    try:
        value.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return not re.search(r"[\x00-\x08\x0a-\x1f\x7f]", value)


def allowed_header(name: str, value: str) -> bool:
    """Whether the answer may carry the header: a sendable one that acts on this answer only."""
    lowered = name.lower()
    if not HEADER_NAME.fullmatch(name) or lowered in FORBIDDEN or lowered.startswith(FORBIDDEN_PREFIXES):
        return False
    if lowered == "content-type" and RUNS_AS_CODE.search(value.split(";")[0]):
        return False
    return _sendable(value)


def _code(value: Any) -> int:
    # 200-599: a 1xx cannot be the final answer of a call (review of plan 18, M1)
    if not is_number(value) or value % 1 or not 200 <= value <= 599:
        raise StepFailed(BAD_CODE)
    return int(value)


# The common codes offered with their names (plan 64): HTTP's own reason phrases, the same in every language
CODES = {200: "200 OK", 201: "201 Created", 204: "204 No Content", 301: "301 Moved Permanently", 302: "302 Found",
         400: "400 Bad Request", 401: "401 Unauthorized", 403: "403 Forbidden", 404: "404 Not Found",
         409: "409 Conflict", 422: "422 Unprocessable Content", 429: "429 Too Many Requests",
         500: "500 Internal Server Error", 503: "503 Service Unavailable"}


class RespondToWebhook(NodeType):
    type = "respondToWebhook"
    label = N_("Respond to webhook")
    description = N_("Gives the webhook's call its answer: a code, a body and headers.")
    group = "action"
    params = [
        {"name": "code", "label": N_("Code"), "kind": "number", "default": 200, "required": True,
         "hint": N_("An HTTP status, 200 to 599."), "suggestions": list(CODES), "suggestion_labels": CODES},
        {"name": "body", "label": N_("Body"), "kind": "choice",
         "choices": ["first_item", "all_items", "text", "json", "empty"],
         "choice_labels": {"first_item": N_("The first item as JSON"), "all_items": N_("All items as a JSON list"),
                           "text": N_("Text"), "json": N_("JSON"), "empty": N_("Nothing")}, "default": "first_item"},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "shown_when": {"body": ["text"]}},
        {"name": "json", "label": N_("JSON"), "kind": "json", "default": {}, "shown_when": {"body": ["json"]}},
        {"name": "headers", "label": N_("Headers"), "kind": "pairs", "default": []},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        if ctx.run.respond is not None and not ctx.run.form_run:  # a form's run: Form ending's
            ctx.run.respond(RespondToWebhook.answer(ctx))
        return {"main": list(ctx.items)}

    @staticmethod
    def answer(ctx: StepContext) -> dict[str, Any]:
        body_kind, data = ctx.param("body", 0), ctx.items_data
        if body_kind == "all_items":
            kind, body = "json", data
        elif body_kind == "text":
            kind, body = "text", text(ctx.param("text", 0))
        elif body_kind == "json":
            kind, body = "json", ctx.param("json", 0)
        elif body_kind == "empty":
            kind, body = "empty", None
        else:
            kind, body = "json", data[0] if data else {}
        headers = [[name, value.strip()] for name, value in pairs(ctx.param("headers", 0))
                   if allowed_header(name, value.strip())]
        code = _code(ctx.param("code", 0))
        if code in (204, 304):  # an answer without a body by its code (review of plan 18, M1)
            kind, body = "empty", None
        answer = {"code": code, "headers": headers, "kind": kind, "body": body}
        if len(json.dumps(answer)) > MAX_ANSWER:
            raise StepFailed(TOO_BIG)
        return answer


def after_last(items: list[Any]) -> dict[str, Any]:
    """The answer after the last step: the first item it gave, as JSON."""
    body = items[0].get("json", {}) if items else {}
    if size_of(body) > MAX_LAST_ITEM:
        return {"code": 500, "kind": "json", "body": {"error": "the answer is larger than 10 MB"}}
    return {"code": 200, "kind": "json", "body": body}


STEPS: tuple[type[NodeType], ...] = (RespondToWebhook,)
