# SPDX-License-Identifier: AGPL-3.0-or-later
"""The five steps of the editor's first version (design of the editor, E3)."""
# Adapted from the prototype (spike/flowyard_spike/engine/nodes/, same author): the same steps
# and parameters, with the kinds of the editor's form.
from __future__ import annotations

import base64
import copy
import json
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .. import webhook_auth
from ..credentials.access import host_allowed
from ..credentials.runtime import mask, secrets_of
from ..engine import StepFailed, patterns
from ..files import FileRef, FileTooLarge, RunFilesFull
from ..i18n_keys import N_
from ..net import client as http
from . import http_secret
from .base import NodeType, StepContext

BAD_FIELD_NAME = N_("A field needs a name; “{name}” is none.")
CANNOT_COMPARE = N_("“{left}” and “{right}” cannot be compared with “{operator}”.")
# HTTP Request (design of runs, B6, B12)
BAD_URL = N_("The URL must start with http:// or https:// and name a host: {url}")
BLOCKED = N_("This address may not be called: {detail}")
TIMED_OUT = N_("The request took longer than {seconds} s.")
REQUEST_FAILED = N_("The request failed: {detail}")
TOO_BIG = N_("The answer is larger than {mb} MB; ask for it as a file.")
TOO_MANY_REDIRECTS = N_("Too many redirects (more than {count}).")
NOT_JSON = N_("The answer is no JSON.")
HTTP_STATUS = N_("The answer was HTTP {status}: {snippet}")
NO_FILE = N_("The item has no file “{name}”.")
FILE_GONE = N_("The file “{name}” of the item is gone.")
FILE_TOO_LARGE = N_("The file is larger than {mb} MB.")
RUN_FILES_FULL = N_("The files of this run would take more room together than they may.")
REQUEST_MESSAGES = {"bad_url": BAD_URL, "blocked": BLOCKED, "timeout": TIMED_OUT, "failed": REQUEST_FAILED,
                    "too_big": TOO_BIG, "redirects": TOO_MANY_REDIRECTS, "not_json": NOT_JSON,
                    "not_listed": http_secret.REDIRECTED}  # a redirect past the secret's hosts (plan 80)

HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
# the conditions of IF, Filter, Switch, the triggers' Only when and the forms (plan 76: does not contain, starts with,
# ends with and is not empty), in the order the step's window offers them
OPERATORS = ["equals", "not_equals", "contains", "not_contains", "starts_with", "ends_with", "greater", "less",
             "is_empty", "is_not_empty", "matches", "not_matches"]
OPERATOR_LABELS = {"equals": N_("equals"), "not_equals": N_("does not equal"), "contains": N_("contains"),
                   "not_contains": N_("does not contain"), "starts_with": N_("starts with"),
                   "ends_with": N_("ends with"), "is_not_empty": N_("is not empty"),
                   "matches": N_("matches the regular expression"),
                   "not_matches": N_("does not match the regular expression"),
                   "greater": N_("is greater than"), "less": N_("is less than"), "is_empty": N_("is empty")}
UNARY = ("is_empty", "is_not_empty")  # conditions that need no value (plan 76)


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
        # How the caller proves itself (plan 40; Token: plan 28, the owner, 30. 11.); the old switch require_token
        # still means Token (webhook_auth.method_of)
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
    former_params = {"require_token": bool}  # plan 28's switch: True means Token (webhook_auth.method_of)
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

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        params = node.get("params") or {}
        return [{"json": {"body": {}, "query": {}, "headers": {}, "method": params.get("method") or "POST",
                          "path": str(params.get("path") or "").strip().strip("/")}}]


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
        # Run in UAT too: at the step, saved with the version (plan 28b; the owner, 30. 11.)
        {"name": "uat_too", "label": N_("Run in UAT too"), "kind": "switch", "default": False,
         "hint": N_("Production runs it always while it is on; UAT only with this.")},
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


# A refused host says the environment and its hosts (the owner, 30. 11.: the list did not look required)
NOT_ITS_HOST = {"production": N_("The credential “{name}” may not go to {host}: its hosts for production are {hosts}."),
                "uat": N_("The credential “{name}” may not go to {host}: its hosts for UAT are {hosts}.")}
NO_HOSTS = {"production": N_("The credential “{name}” has no hosts for production: fill in where its values may go, "
                             "such as {host}."),
            "uat": N_("The credential “{name}” has no hosts for UAT: fill in where its values may go, such as {host}.")}


def _authenticate(ctx: StepContext, url: Any, headers: list[tuple[str, str]],
                  params: list[tuple[str, str]]) -> tuple[tuple[str, ...], Any, list[str]]:
    """Put the chosen credential's values where its type says (plan 21), only for an allowed host; the
    names of the headers that carry them, who they may follow on a redirect, and what to mask in the step's
    own words (before they are cut: review of plan 21)."""
    if not (ctx.node.get("credentials") or {}).get("auth"):
        return (), None, []
    values = ctx.credential("auth")
    hidden = secrets_of(values)
    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    if not host_allowed(host, values.hosts):
        environment = "production" if getattr(values, "environment", "uat") == "production" else "uat"
        if not values.hosts:
            raise StepFailed(NO_HOSTS[environment], name=values.name, host=host[:200])
        raise StepFailed(NOT_ITS_HOST[environment], name=values.name, host=host[:200],
                         hosts=", ".join(values.hosts)[:500])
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
        {"name": "method", "label": N_("Method"), "kind": "choice", "choices": HTTP_METHODS, "default": "GET"},
        {"name": "url", "label": N_("URL"), "kind": "text", "default": "", "required": True},
        {"name": "query", "label": N_("Query parameters"), "kind": "pairs", "default": []},
        {"name": "headers", "label": N_("Headers"), "kind": "pairs", "default": []},
        {"name": "body", "label": N_("JSON body"), "kind": "json", "default": None},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "default": 30,
         "hint": N_("From 1 to 300 seconds.")},
        {"name": "fail_on_status", "label": N_("Fail on an error code (400 and above)"), "kind": "switch",
         "default": True},
        {"name": "response", "label": N_("Answer"), "kind": "choice", "choices": list(http.ANSWER_FORMS),
         "choice_labels": {"auto": N_("Automatically"), "json": N_("JSON"), "text": N_("Text"), "file": N_("File")},
         "default": "auto", "hint": N_("Automatically: a file when the answer is neither JSON nor text.")},
        {"name": "send_file", "from_input": "file",
         "label": N_("Send a file of the item"), "kind": "text", "default": "",
         "hint": N_("The name of the item's file, e.g. file; empty sends none.")},
        {"name": "send_as", "label": N_("Send as"), "kind": "choice", "choices": ["body", "form"],
         "choice_labels": {"body": N_("JSON body, or the file as the body"),
                           "form": N_("A form: the JSON body's fields, and the file as a part")}, "default": "body",
         "hint": N_("A form without a file goes urlencoded, with one as multipart.")},  # plan 80
        {"name": "ignore_certificate", "label": N_("Do not check the server's certificate"), "kind": "switch",
         "default": False, "hint": N_("Only for a server of your own with a self-signed certificate: anybody on the "
                                      "way could read and change the call.")},  # plan 80
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        method = str(ctx.param("method", index) or "GET").strip().upper()
        mark = {"secret": http_secret.mark()}  # {{ secret }} of this call only (security review of 1.2.0)
        params = _pairs(ctx.param("query", index, mark))
        headers = _pairs(ctx.param("headers", index, mark))
        body = ctx.param("body", index, mark) if method not in ("GET", "HEAD") else None
        timeout = _timeout(ctx.param("timeout_seconds", index), ctx.run.deadline)
        sending: dict[str, Any] = {"json_body": None if body in (None, "") else body}
        name = str(ctx.param("send_file", index) or "").strip()
        opened = None
        hidden: list[str] = []
        try:
            if name:
                ref = (item.get("binary") or {}).get(name)
                if not isinstance(ref, dict):
                    raise StepFailed(NO_FILE, name=name)
                ref = FileRef.from_json(ref)
                try:
                    opened = ctx.run.open_file(ref)
                except FileNotFoundError:
                    raise StepFailed(FILE_GONE, name=name) from None
                if ctx.param("send_as", index) == "form":
                    fields = body if isinstance(body, dict) else {}
                    sending = {"data": {str(key): _text(value) for key, value in fields.items()},
                               "files": {name: (ref.name, opened, ref.mime)}}
                else:
                    sending = {"content": opened}
                    if not any(key.lower() == "content-type" for key, _value in headers):
                        headers.append(("Content-Type", ref.mime))
            elif ctx.param("send_as", index) == "form":  # a form without a file: urlencoded (plan 80)
                fields = sending["json_body"] if isinstance(sending["json_body"], dict) else {}
                sending = {"data": {str(key): _text(value) for key, value in fields.items()}}
            fail_status = ctx.param("fail_on_status", index) not in (False, "false", "0", 0)
            url, headers[:], params[:], sending, hidden, only = http_secret.placed(
                ctx, ctx.param("url", index, mark), headers, params, sending, mark["secret"])
            secret_headers, keep, more_hidden = _authenticate(ctx, url, headers, params)
            hidden = hidden + more_hidden
            answer = http.send(method, url, params=params, headers=headers, timeout=timeout,
                               allowed=ctx.run.allowed_hosts, form=ctx.param("response", index) or "auto",
                               to_file=lambda raw, name, mime: ctx.run.save_file(raw, mask(name, hidden), mime),
                               fail_status=fail_status, secret_headers=secret_headers,
                               keep_secrets=keep, verify=ctx.param("ignore_certificate", index) is not True,
                               only_hosts=only, **sending)
        except http.RequestFailed as failed:
            raise StepFailed(REQUEST_MESSAGES[failed.kind], **mask(failed.values, hidden)) from None
        except FileTooLarge as large:
            raise StepFailed(FILE_TOO_LARGE, mb=large.limit // 2**20) from None
        except RunFilesFull:
            raise StepFailed(RUN_FILES_FULL) from None
        finally:
            if opened is not None:
                opened.close()
        if fail_status and answer.status >= 400:
            snippet = "" if answer.body is None else str(answer.body)
            raise StepFailed(HTTP_STATUS, status=answer.status, snippet=mask(snippet, hidden)[:200])
        made: dict[str, Any] = {"json": {"status": answer.status, "headers": answer.headers, "body": answer.body}}
        if answer.file is not None:
            made["binary"] = {"file": answer.file.to_json()}
        return [made]


class If(NodeType):
    type = "if"
    label = N_("IF")
    description = N_("Sends each item on to true or false.")
    group = "logic"
    outputs = ("true", "false")
    output_labels = {"true": N_("true#an output of IF"), "false": N_("false#an output of IF")}
    params = [
        {"name": "conditions", "label": N_("Conditions"), "kind": "conditions", "default": [], "required": True,
         "choices": OPERATORS, "choice_labels": OPERATOR_LABELS},
        {"name": "combine", "label": N_("Combine"), "kind": "choice", "choices": ["all", "any"],
         "choice_labels": {"all": N_("All conditions"), "any": N_("Any condition")}, "default": "all"},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        # Adapted from the prototype (spike/flowyard_spike/engine/nodes/if_node.py, same author).
        found = [compare(row.get("operator", "equals"), row.get("left"), row.get("right"))
                 for row in ctx.param("conditions", index) or [] if isinstance(row, dict)]
        passed = all(found) if ctx.param("combine", index) != "any" else any(found)
        return {"true" if passed else "false": [item]}


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _bool_text(value: Any) -> bool | None:
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def values_equal(left: Any, right: Any) -> bool:
    """Equality with light coercion: 5 equals "5", True equals "true"."""
    if isinstance(left, bool) or isinstance(right, bool):
        left_bool = left if isinstance(left, bool) else _bool_text(left)
        right_bool = right if isinstance(right, bool) else _bool_text(right)
        return left_bool is not None and right_bool is not None and left_bool == right_bool
    if left == right:
        return True
    if isinstance(left, str) and isinstance(right, str):
        return False
    left_number, right_number = _number(left), _number(right)
    return left_number is not None and right_number is not None and left_number == right_number


def _as_text(value: Any) -> str:
    """A value as a condition reads it as text: true and false as words, None as nothing, the rest as written."""
    if value is None:
        return ""
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, dict)) and len(value) == 0)


def compare(operator: str, left: Any, right: Any) -> bool:
    """One condition of IF (OPERATORS); StepFailed for values that cannot be ordered."""
    if operator == "equals":
        return values_equal(left, right)
    if operator == "not_equals":
        return not values_equal(left, right)
    if operator == "is_empty":
        return is_empty(left)
    if operator == "is_not_empty":
        return not is_empty(left)
    if operator in ("starts_with", "ends_with"):  # as text (plan 76); nothing starts or ends with anything
        if left is None:
            return False
        text, part = _as_text(left), _as_text(right)
        return text.startswith(part) if operator == "starts_with" else text.endswith(part)
    if operator == "not_contains":
        return not compare("contains", left, right)
    if operator in ("matches", "not_matches"):  # the right side is the pattern (engine/patterns.py; plan 18)
        try:
            found = patterns.test(left, right)
        except patterns.PatternFailed as failed:
            raise StepFailed(failed.message, **failed.values) from None
        return found if operator == "matches" else not found
    if operator == "contains":
        if left is None:
            return False
        if isinstance(left, list):
            return any(values_equal(element, right) for element in left)
        if isinstance(left, dict):
            return str(right) in left
        return ("" if right is None else str(right)) in str(left)
    left_number, right_number = _number(left), _number(right)
    if left_number is not None and right_number is not None:
        first, second = left_number, right_number
    elif isinstance(left, str) and isinstance(right, str):
        first, second = left, right
    else:
        raise StepFailed(CANNOT_COMPARE, left=str(left)[:100], right=str(right)[:100], operator=operator)
    return first > second if operator == "greater" else first < second


def _set_path(target: dict[str, Any], dotted: str, value: Any) -> None:
    """`value` at a dotted path ("a.b.c"), making (or replacing) the objects on the way."""
    parts = dotted.split(".")
    if any(not part.strip() for part in parts):
        raise StepFailed(BAD_FIELD_NAME, name=dotted)
    current = target
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = current[part] = {}
        current = child
    current[parts[-1]] = value


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return "" if value is None else str(value)


def _pairs(value: Any) -> list[tuple[str, str]]:
    """Name/value rows (or an object an expression gave) as pairs; rows without a name are left out."""
    if isinstance(value, dict):
        return [(str(key), _text(inner)) for key, inner in value.items()]
    return [(str(row["name"]).strip(), _text(row.get("value"))) for row in value or []
            if isinstance(row, dict) and str(row.get("name") or "").strip()]


def _timeout(value: Any, deadline: float) -> float:
    """The parameter within 1 to 300 seconds (30 when it is no number), and never past the run's end."""
    seconds = _number(value)
    seconds = 30.0 if seconds is None or seconds != seconds else min(max(seconds, 1.0), 300.0)
    return max(1.0, min(seconds, deadline - time.monotonic()))


class SetFields(NodeType):
    type = "set"
    label = N_("Set fields")
    description = N_("Adds or changes fields of each item.")
    group = "data"
    params = [
        {"name": "fields", "label": N_("Fields"), "kind": "pairs", "default": [], "required": True},
        {"name": "keep_others", "label": N_("Keep other fields"), "kind": "switch", "default": True},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        # Adapted from the prototype (spike/flowyard_spike/engine/nodes/set_node.py, same author).
        keep = ctx.param("keep_others", index)
        data = copy.deepcopy(item.get("json", {})) if keep in (True, "true", "1", 1) else {}
        for row in ctx.param("fields", index) or []:
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name.strip():
                raise StepFailed(BAD_FIELD_NAME, name=str(name or ""))
            _set_path(data, name.strip(), row.get("value"))
        return [{"json": data, "binary": item.get("binary") or {}}]


STEPS: tuple[type[NodeType], ...] = (ManualTrigger, WebhookTrigger, ScheduleTrigger, ErrorTrigger, HttpRequest, If,
                                     SetFields)
