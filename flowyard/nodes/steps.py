# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of the editor's first version (design of the editor, E3): the triggers by hand, by a webhook, on a schedule
and on an error; HTTP Request, IF and Set fields."""
# Adapted from Flowyard's prototype (same author): the same steps and parameters, with the kinds of the editor's form.
from __future__ import annotations

import base64
import contextlib
import copy
from datetime import UTC, datetime
from typing import Any

from .. import webhook_auth
from ..credentials.runtime import mask, secrets_of
from ..engine import StepFailed
from ..engine.alike import trimmed
from ..engine.fields import is_there
from ..i18n_keys import N_
from ..masking import cut
from ..net import client as http
from ..net.hosts import host_allowed
from . import http_secret
from .base import CALL_SECONDS, UAT_TOO, NodeType, StepContext
from .conditions import COMBINE, CONDITIONS, hold
from .values import BAD_FIELD_NAME, pairs, put, text

HTTP_STATUS = N_("The answer was HTTP {status}: {snippet}")
NO_FORM = N_("To send a form, the JSON body is an object: the names of its fields and their values.")

HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


class ManualTrigger(NodeType):
    type = "manualTrigger"
    label = N_("Manual trigger")
    description = N_("Starts the workflow when you run it by hand.")
    group = "trigger"
    inputs = ()
    params = []


class WebhookTrigger(NodeType):
    type = "webhookTrigger"
    label = N_("Webhook")
    description = N_("Starts the workflow when its address is called.")
    group = "trigger"
    inputs = ()
    params = [
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True,
         "hint": N_("The end of the address, e.g. orders/new.")},
        {"name": "method", "label": N_("HTTP method"), "kind": "choice", "choices": HTTP_METHODS, "default": "POST"},
        {"name": "respond", "label": N_("Answer"), "kind": "choice", "choices": ["immediately", "after_last", "respond_step"],
         "choice_labels": {"immediately": N_("At once"), "after_last": N_("After the last step"),
                           "respond_step": N_("When Respond to webhook answers")},
         "default": "immediately"},
        # How the caller proves itself (plan 40; Token: plan 28, the owner, 30. 11.)
        {"name": "auth", "label": N_("Caller proves itself"), "kind": "choice", "choices": list(webhook_auth.AUTHS),
         "choice_labels": webhook_auth.AUTHS, "default": "none",
         "hint": N_("Token: Authorization: Bearer and the step's token. User and password: Authorization: Basic. "
                    "Signature: an HMAC of the body in a header, with a shared secret.")},
        {"name": "signature_header", "label": N_("Signature header"), "kind": "text",
         "default": webhook_auth.DEFAULT_HEADER, "shown_when": {"auth": ["hmac"]},
         "hint": N_("Such as X-Hub-Signature-256 or X-Shopify-Hmac-Sha256.")},
        {"name": "signature_algorithm", "label": N_("Algorithm"), "kind": "choice",
         "choices": list(webhook_auth.ALGORITHMS), "choice_labels": webhook_auth.ALGORITHMS, "default": "sha256",
         "shown_when": {"auth": ["hmac"]}},
        {"name": "signature_encoding", "label": N_("Written as"), "kind": "choice",
         "choices": list(webhook_auth.ENCODINGS), "choice_labels": webhook_auth.ENCODINGS, "default": "hex",
         "shown_when": {"auth": ["hmac"]}},
        {"name": "signature_prefix", "label": N_("Prefix"), "kind": "text", "default": "",
         "shown_when": {"auth": ["hmac"]}, "hint": N_("Text before the signature, such as sha256=; empty: none.")},
    ]
    # how the services that send signed webhooks sign them (plan 64; their public documentation): the four fields at once
    fill_ins = (
        {"label": "GitHub", "values": {"signature_header": "X-Hub-Signature-256", "signature_algorithm": "sha256",
                                       "signature_encoding": "hex", "signature_prefix": "sha256="}},
        {"label": "Gitea", "values": {"signature_header": "X-Gitea-Signature", "signature_algorithm": "sha256",
                                      "signature_encoding": "hex", "signature_prefix": ""}},
        {"label": "Shopify", "values": {"signature_header": "X-Shopify-Hmac-Sha256", "signature_algorithm": "sha256",
                                        "signature_encoding": "base64", "signature_prefix": ""}},
    )
    credential_slots = [
        {"name": "basic", "label": N_("Caller's user and password"), "types": ["basic"], "shown_when": {"auth": ["basic"]}},
        {"name": "signature", "label": N_("Shared secret"), "types": ["secret"], "shown_when": {"auth": ["hmac"]}},
    ]


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class ScheduleTrigger(NodeType):
    """Starts the workflow on a schedule (design of runs, B3), in the instance's time zone: every while, at a time on
    chosen days, or by a cron (plan 63; flowyard/cron.py)."""
    type = "scheduleTrigger"
    label = N_("Schedule")
    description = N_("Starts the workflow every while, at a time on chosen days, or by a cron.")
    group = "trigger"
    inputs = ()
    params = [
        {"name": "mode", "label": N_("When"), "kind": "choice", "choices": ["every", "at", "cron"],
         "choice_labels": {"every": N_("Every while"), "at": N_("At a time"), "cron": N_("By a cron")},
         "default": "every"},
        {"name": "every", "label": N_("Every"), "kind": "number", "default": 15, "shown_when": {"mode": ["every"]},
         "hint": N_("1 to 1440 minutes, or 1 to 168 hours.")},
        {"name": "unit", "label": N_("Unit"), "kind": "choice", "choices": ["minutes", "hours"],
         "choice_labels": {"minutes": N_("Minutes"), "hours": N_("Hours")}, "default": "minutes",
         "shown_when": {"mode": ["every"]}},
        {"name": "at", "label": N_("At (HH:MM)"), "kind": "text", "default": "08:00", "shown_when": {"mode": ["at"]},
         "hint": N_("In the time zone of the instance (Settings → Interface)."), "widget": "time"},  # plan 64
        {"name": "days", "label": N_("Days"), "kind": "choice", "choices": ["every_day", "weekdays", "weekend", "custom"],
         "choice_labels": {"every_day": N_("Every day"), "weekdays": N_("Monday to Friday"),
                           "weekend": N_("Saturday and Sunday"), "custom": N_("Chosen days")},
         "default": "every_day", "shown_when": {"mode": ["at"]}},
        # ticked in the editor, kept as the text "mon, wed" (TODO, 3. 12.: was typed)
        {"name": "custom_days", "label": N_("Chosen days"), "kind": "choices", "choices": list(DAYS),
         "choice_labels": {"mon": N_("Monday"), "tue": N_("Tuesday"), "wed": N_("Wednesday"), "thu": N_("Thursday"),
                           "fri": N_("Friday"), "sat": N_("Saturday"), "sun": N_("Sunday")},
         "default": "", "shown_when": {"mode": ["at"], "days": ["custom"]}},
        # built by clicking in the step's window ("cron": the editor's CronField; plan 63)
        {"name": "cron", "label": N_("Cron"), "kind": "text", "cron": True, "default": "0 8 * * *",
         "shown_when": {"mode": ["cron"]},
         "hint": N_("Minute, hour, day of the month, month, day of the week; in the time zone of the instance.")},
        UAT_TOO,
    ]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        now = datetime.now(UTC).isoformat()  # the time a run by hand takes as its slot
        return [{"json": {"scheduled_at": now, "fired_at": now}}]


class ErrorTrigger(NodeType):
    """Starts the workflow when a run in production fails and its start step chose this step, or this
    workflow, as its Action on failure (spec 2026-11-28-flowyard-action-on-failure-design.md)."""
    type = "errorTrigger"
    label = N_("On error")
    description = N_("Starts the workflow when a run in production fails and its start step chose this step.")
    group = "trigger"
    inputs = ()
    params = []

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        # a made-up failure, for a run by hand
        return [{"json": {"workflow": {"id": 0, "name": "Example"},
                          "execution": {"id": 0, "url": "", "environment": "production", "trigger": "webhookTrigger",
                                        "started_at": datetime.now(UTC).isoformat(), "error": "An example error.",
                                        "error_step": "HTTP Request"}}}]


def authenticate(ctx: StepContext, url: Any, headers: list[tuple[str, str]],
                 params: list[tuple[str, str]]) -> tuple[tuple[str, ...], Any, list[str]]:
    """Put the chosen credential's values where its type says (plan 21), only for an allowed host; the
    names of the headers that carry them, who they may follow on a redirect, and what to mask in the step's
    own words (before they are cut: review of plan 21)."""
    if not (ctx.node.get("credentials") or {}).get("auth"):
        return (), None, []
    values = ctx.credential("auth")
    hidden = secrets_of(values)
    values.check_host(url)
    if values.kind == "query":
        params.append((values.get("name", ""), values.get("value", "")))
        return (), None, hidden
    if values.kind == "header":
        name, value = values.get("name", ""), values.get("value", "")
    elif values.kind == "basic":
        name = "Authorization"
        value = "Basic " + base64.b64encode(f"{values.get('user', '')}:{values.get('password', '')}".encode()).decode()
    elif values.kind == "oauth2":  # the run's worker put the access token in (plan 45)
        name, value = "Authorization", f"Bearer {values.get('access_token', '')}"
    else:
        name, value = "Authorization", f"Bearer {values.get('token', '')}"
    headers[:] = [(key, given) for key, given in headers if key.lower() != name.lower()] + [(name, value)]
    return (name, "authorization"), (lambda other: host_allowed(other, values.hosts)), hidden


class HttpRequest(NodeType):
    type = "httpRequest"
    label = N_("HTTP Request")
    description = N_("Calls an address on the web and passes on its answer.")
    group = "action"
    credential_slots = [{"name": "auth", "label": N_("Authentication"),
                         "types": ["header", "bearer", "basic", "query", "oauth2"], "optional": True},
                        # plan 80: a password the call sends (a PFX's), where {{ secret }} stands, only to its hosts
                        {"name": "secret", "label": N_("Secret for {{ secret }}"), "types": ["secret"],
                         "optional": True}]
    params = [
        {"name": "method", "label": N_("Method"), "kind": "choice", "choices": [*HTTP_METHODS, "HEAD"], "default": "GET"},
        {"name": "url", "label": N_("URL"), "kind": "text", "default": "", "required": True, "holds": "address"},
        {"name": "query", "label": N_("Query parameters"), "kind": "pairs", "default": []},
        {"name": "headers", "label": N_("Headers"), "kind": "pairs", "default": []},
        {"name": "body", "label": N_("JSON body"), "kind": "json", "default": None},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 30,
         "hint": N_("From 1 to 300 seconds.")},
        {"name": "fail_on_status", "label": N_("Fail on an error code (400 and above)"), "kind": "switch",
         "default": True},
        {"name": "response", "label": N_("Answer"), "kind": "choice", "choices": list(http.ANSWER_FORMS),
         "choice_labels": {"auto": N_("Automatically"), "json": N_("JSON"), "text": N_("Text"), "file": N_("File")},
         "default": "auto", "hint": N_("Automatically: a file when the answer is neither JSON nor text.")},
        {"name": "give", "label": N_("Pass on"), "kind": "choice", "choices": ["answer", "body"],
         "choice_labels": {"answer": N_("The whole answer: status, headers and body"),
                           "body": N_("Only the body: its fields, or an item for each element of a list")}, "default": "answer",
         "hint": N_("A body that is only a text or a number stands in the field data.")},  # plan 89
        {"name": "send_file", "from_input": "file",
         "label": N_("Send a file of the item"), "kind": "text", "default": "",
         "hint": N_("The name of the item's file, e.g. file; empty sends none.")},
        {"name": "send_as", "label": N_("Send as"), "kind": "choice", "choices": ["body", "form"],
         "choice_labels": {"body": N_("JSON body, or the file as the body"),
                           "form": N_("A form: the JSON body's fields, and the file as a part")}, "default": "body",
         "hint": N_("A form without a file goes urlencoded, with one as multipart.")},  # plan 80
        {"name": "file_part", "label": N_("Name of the file in the form"), "kind": "text", "default": "",
         "shown_when": {"send_as": ["form"]}, "hint": N_("Empty: its name in the item.")},  # plan 89, task 8
        {"name": "ignore_certificate", "label": N_("Do not check the server's certificate"), "kind": "switch",
         "default": False, "hint": N_("Only for a server of your own with a self-signed certificate: anybody on the "
                                      "way could read and change the call.")},  # plan 80
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        method = str(ctx.param("method", index) or "GET").strip().upper()
        http_secret.check(ctx)
        mark = {"secret": http_secret.mark()}  # {{ secret }} of this call only (security review of 1.2.0)
        params, headers = (pairs(ctx.param(name, index, mark)) for name in ("query", "headers"))
        body = ctx.param("body", index, mark)
        body = None if body == "" else body
        as_form = ctx.param("send_as", index) == "form"
        if as_form and not isinstance(body, (dict, type(None))):
            raise StepFailed(NO_FORM)
        name = ctx.text("send_file", index)
        ref, opened = ctx.open(item, name) if name else (None, contextlib.nullcontext())
        with opened:
            sending: dict[str, Any] = {"json_body": body}
            if as_form:  # urlencoded, or with a file multipart (plan 80)
                sending = {"data": {str(key): text(value) for key, value in (body or {}).items()}}
                if name:
                    sending["files"] = {ctx.text("file_part", index, name): (ref.name, opened, ref.mime)}
            elif name:
                sending = {"content": opened}
                if not any(key.lower() == "content-type" for key, _value in headers):
                    headers.append(("Content-Type", ref.mime))
            fail_status = ctx.param("fail_on_status", index) is not False
            url, headers, params, sending, hidden, only = http_secret.placed(
                ctx, ctx.param("url", index, mark), headers, params, sending, mark["secret"])
            secret_headers, keep, more_hidden = authenticate(ctx, url, headers, params)
            hidden += more_hidden
            answer = ctx.call(method, url, seconds=ctx.param("timeout_seconds", index), hidden=hidden, params=params,
                              headers=headers, form=ctx.param("response", index) or "auto", fail_status=fail_status,
                              to_file=lambda raw, name, mime: ctx.save(raw, mask(name, hidden), mime),
                              secret_headers=secret_headers, keep_secrets=keep, only_hosts=only,
                              secret_body=only is not None, verify=ctx.param("ignore_certificate", index) is not True,
                              **sending)
        if fail_status and answer.status >= 400:
            raise StepFailed(HTTP_STATUS, status=answer.status, snippet=cut(mask(text(answer.body), hidden), 200))
        files = {"binary": {"file": answer.file}} if answer.file is not None else {}
        body = trimmed(answer.body) if answer.is_text else answer.body
        if ctx.param("give", index) == "body":
            return [{"json": one, **files} for one in _as_items(None if files else body)]
        return [{"json": {"status": answer.status, "headers": answer.headers, "body": body}, **files}]


def _as_items(body: Any) -> list[dict[str, Any]]:
    """The body as data of items (plan 89): an object as it is, a list as an item for each element, what is neither under
    "data"; nothing is one empty item."""
    if body in (None, ""):
        return [{}]
    return [one if isinstance(one, dict) else {"data": one} for one in (body if isinstance(body, list) else [body])]


class If(NodeType):
    type = "if"
    label = N_("IF")
    description = N_("Sends each item on to true or false.")
    group = "logic"
    outputs = ("true", "false")
    output_labels = {"true": N_("true#an output of IF"), "false": N_("false#an output of IF")}
    params = [{**CONDITIONS, "required": True}, COMBINE]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        passed = hold(ctx.param("conditions", index), ctx.param("combine", index))
        return {"true" if passed else "false": [item]}


class SetFields(NodeType):
    type = "set"
    label = N_("Set fields")
    description = N_("Adds or changes fields of each item.")
    group = "data"
    params = [
        {"name": "fields", "label": N_("Fields"), "kind": "pairs", "default": [], "required": True, "names_fields": True},
        {"name": "keep_others", "label": N_("Keep other fields"), "kind": "switch", "default": True},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        data = copy.deepcopy(item.get("json", {})) if ctx.param("keep_others", index) else {}
        for row in ctx.param("fields", index) or []:
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise StepFailed(BAD_FIELD_NAME, name=str(name or ""))
            put(data, name if is_there(data, name) else name.strip(), row.get("value"))  # as Insert writes the name of a field that is there
        return [{"json": data, "binary": item.get("binary") or {}}]


STEPS: tuple[type[NodeType], ...] = (ManualTrigger, WebhookTrigger, ScheduleTrigger, ErrorTrigger, HttpRequest, If,
                                     SetFields)
