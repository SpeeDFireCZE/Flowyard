# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of a workflow exported from n8n (plan 79) as Flowyard's: one mapper a type, from the parameters its file
holds to a step of Flowyard with its outputs and inputs in n8n's order. A mapper gives None when the node does what no
step here does (in that version or that mode): it then becomes a placeholder (flowyard/foreign/__init__.py).

The format is the export's, for interoperability (the owner, 11. 12. 2026: a direct link with n8n, its own export);
nothing of n8n's code or texts is taken."""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import strict_json
from ..i18n_keys import N_
from ..nodes.conditions import UNARY
from ..nodes.values import as_dict, as_list
from .expressions import json_template, rewrite

CONDITION_CHANGED = N_("From n8n: the condition {operation} has no counterpart here and became {operator}: check it.")
WAIT_CUT = N_("From n8n: a Wait of {seconds} s became 300 s, the longest here.")
CODE_CHECK = N_("From n8n: check the code. There an item holds its data under json; here the code gets and returns "
                "the data itself.")
PARTLY = N_("From n8n: these of its settings have no counterpart here: {settings}")
JAVASCRIPT_LEFT = N_("From n8n: check {fields}: their expressions still hold JavaScript.")
SECRET_OUT = N_("From n8n: a password was typed into {fields}; the call puts its Secret credential there now: make "
                "one of it, with its hosts, and choose it for the step.")
SECRET_LEFT = N_("From n8n: {fields} may be another password typed into the call, and a step takes one: it stays in the "
                 "workflow. Put it into a credential for signing in, or into a variable.")
MAX_CASES = 25  # Switch's cases at most (nodes/flow.py; code review of 1.2.0)
# a value typed under such a name is a secret: into a credential, never into the workflow (plan 80; the owner, 11. 12.)
SECRET_NAMES = re.compile(r"passw|passphrase|passcode|(?<!by)(?<!com)pass(?![a-z])|pwd|secret|token(?![a-z])|api[_-]?key"
                          r"|private[_-]?key|authorization", re.IGNORECASE)  # no passengers, tokenize or max_tokens
NO_SECRET = re.compile(r"(?:page|next|prev(?:ious)?|continuation|sync)[_-]?token", re.IGNORECASE)  # where a list goes on


def names_a_secret(name: Any) -> bool:
    return bool(SECRET_NAMES.search(str(name))) and not NO_SECRET.search(str(name))


@dataclass
class Said:
    """What a mapper says about its step: fields whose expressions keep JavaScript, sentences (key, values) and
    settings left out."""
    fields: list[str] = field(default_factory=list)
    sentences: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)

    def x(self, value: Any, name: str) -> Any:
        made, left = rewrite(value)
        if left and name not in self.fields:
            self.fields.append(name)
        return made

    def text(self, value: Any, name: str) -> str:
        made = self.x(value, name)
        if isinstance(made, bool):
            return "true" if made else "false"
        return "" if made is None else str(made)

    def rest(self, given: dict[str, Any], used: tuple[str, ...], prefix: str = "") -> None:
        """The settings not used and not empty, said by their names."""
        self.dropped.extend(prefix + key for key, value in given.items()
                            if key not in used and value not in ({}, [], "", None, False))


@dataclass
class Made:
    type: str
    params: dict[str, Any]
    outputs: tuple[str, ...] = ("main",)
    inputs: tuple[str, ...] = ("main",)
    # the name n8n gave the file this step's answer is (HTTP Request: Flowyard's is always "file"), and the params that
    # name a file of the item, with n8n's value (flowyard/foreign/after.py renames them after such a step)
    answer_file: str | None = None
    file_params: dict[str, Any] = field(default_factory=dict)


Mapper = Callable[[dict[str, Any], float, Said], "Made | None"]
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def whole(value: Any, low: int, high: int, default: int) -> int:
    """A whole number from `low` to `high`, the nearest there is; `default` for what is none (Infinity too)."""
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        number = default
    return max(low, min(high, number))


def _pairs(rows: Any, said: Said, name: str) -> list[dict[str, str]]:
    return [{"name": str(row.get("name", "")), "value": said.text(row.get("value", ""), name)}
            for row in as_list(rows) if isinstance(row, dict)]


def _webhook(p: dict[str, Any], _v: float, said: Said) -> Made:
    methods = p.get("httpMethod", "GET")
    methods = methods if isinstance(methods, list) and methods else [methods]
    path = "".join(char if char.isascii() and (char.isalnum() or char in "-_.~/") else "-"
                   for char in str(p.get("path") or "").strip().strip("/"))[:200]
    respond = {"lastNode": "after_last", "responseNode": "respond_step"}.get(p.get("responseMode"), "immediately")
    said.rest(p, ("httpMethod", "path", "responseMode", "options", "authentication"))
    said.rest(as_dict(p.get("options")), (), "options.")
    if p.get("authentication", "none") != "none":
        said.dropped.append("authentication")
    return Made("webhookTrigger", {"path": path, "respond": respond, "method": _method(methods[0], METHODS, said, methods[1:])},
                inputs=())


def _method(given: Any, known: tuple[str, ...], said: Said, more: Any = ()) -> str:
    """The method, or GET for one no step here has, which is said: OPTIONS became GET without a word (audit of 24. 12.
    2026)."""
    said.dropped.extend(f"method: {one}" for one in ([] if given in known else [given]) + list(more))
    return given if given in known else "GET"


DAYS = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _schedule(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    times = [one for one in as_list(as_dict(p.get("rule")).get("interval")) if isinstance(one, dict)]
    if not times:
        return None
    if len(times) > 1:
        said.dropped.append("rule")
    one = times[0]
    kind = one.get("field", "days")
    hour, minute = whole(one.get("triggerAtHour"), 0, 23, 0), whole(one.get("triggerAtMinute"), 0, 59, 0)
    if kind in ("seconds", "minutes", "hours"):
        if kind == "seconds":
            said.dropped.append("seconds")
        if kind == "hours" and minute:
            said.dropped.append("triggerAtMinute")
        every = whole(one.get(f"{kind}Interval"), 1, 1000, 1) if kind != "seconds" else 1
        return Made("scheduleTrigger", {"mode": "every", "every": every,
                                        "unit": "hours" if kind == "hours" else "minutes"}, inputs=())
    if kind == "days":
        days = whole(one.get("daysInterval"), 1, 31, 1)
        if days == 1:
            return Made("scheduleTrigger", {"mode": "at", "at": f"{hour:02}:{minute:02}", "days": "every_day"},
                        inputs=())
        cron = f"{minute} {hour} */{days} * *"
    elif kind == "weeks":
        chosen = [DAYS[whole(day, 0, 6, 0)] for day in as_list(one.get("triggerAtDay"))] or ["sun"]
        if whole(one.get("weeksInterval"), 1, 52, 1) > 1:
            said.dropped.append("weeksInterval")
        cron = f"{minute} {hour} * * {','.join(dict.fromkeys(chosen))}"
    elif kind == "months":
        months = whole(one.get("monthsInterval"), 1, 12, 1)
        day = whole(one.get("triggerAtDayOfMonth"), 1, 31, 1)
        cron = f"{minute} {hour} {day} {'*' if months == 1 else f'*/{months}'} *"
    elif kind == "cronExpression":
        parts = str(one.get("expression") or "").split()
        cron = " ".join(parts[1:] if len(parts) == 6 else parts)  # n8n's may start with the seconds
    else:
        return None
    return Made("scheduleTrigger", {"mode": "cron", "cron": cron}, inputs=())


def _telegram(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("resource", "message") != "message" or p.get("operation", "sendMessage") != "sendMessage":
        return None
    more = dict(as_dict(p.get("additionalFields")))
    params = {"chat_id": said.text(p.get("chatId", ""), "chat_id"), "text": said.text(p.get("text", ""), "text")}
    mode = more.pop("parse_mode", None)
    if mode:
        params["format"] = "html" if mode == "HTML" else "markdown"
    if more.pop("disable_notification", False):
        params["silent"] = True
    said.rest(more, (), "additionalFields.")
    said.rest(p, ("resource", "operation", "chatId", "text", "additionalFields"))
    return Made("telegramSend", params)


def _ssh(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("resource", "command") != "command" or p.get("operation", "execute") != "execute":
        return None
    command = said.text(p.get("command", ""), "command")
    folder = p.get("cwd", "/")
    if isinstance(folder, str) and folder not in ("", "/"):
        if folder.startswith("="):
            said.dropped.append("cwd")
        else:
            command = f"cd {shlex.quote(folder)} && {command}"
    said.rest(p, ("resource", "operation", "command", "cwd"))
    return Made("ssh", {"command": command})


OPERATORS = {"equals": "equals", "equal": "equals", "notEquals": "not_equals", "notEqual": "not_equals",
             "contains": "contains", "notContains": "not_contains", "startsWith": "starts_with",
             "endsWith": "ends_with", "gt": "greater", "larger": "greater", "lt": "less", "smaller": "less",
             "empty": "is_empty", "isEmpty": "is_empty", "notEmpty": "is_not_empty", "isNotEmpty": "is_not_empty",
             "regex": "matches", "notRegex": "not_matches", "true": "equals", "false": "equals"}
NEAR = {"gte": "greater", "largerEqual": "greater", "lte": "less", "smallerEqual": "less", "after": "greater",
        "before": "less", "afterOrEquals": "greater", "beforeOrEquals": "less", "exists": "is_not_empty",
        "notExists": "is_empty"}


def _operator(operation: Any, said: Said) -> str:
    if operation in OPERATORS:
        return OPERATORS[operation]
    near = NEAR.get(operation, "equals")
    said.sentences.append((CONDITION_CHANGED, {"operation": str(operation), "operator": near}))
    return near


def _condition(left: Any, operation: Any, right: Any, said: Said, name: str) -> dict[str, str]:
    operator = _operator(operation, said)
    if operation in ("true", "false"):
        right = operation
    return {"left": said.text(left, name), "operator": operator,
            "right": "" if operator in UNARY else said.text(right, name)}


def _conditions(p: dict[str, Any], version: float, said: Said) -> tuple[list[dict[str, str]], str]:
    if version >= 2:
        found = as_dict(p.get("conditions"))
        rows = [_condition(one.get("leftValue"), as_dict(one.get("operator")).get("operation"), one.get("rightValue"),
                           said, "conditions")
                for one in as_list(found.get("conditions")) if isinstance(one, dict)]
        return rows, "any" if found.get("combinator") == "or" else "all"
    rows = [_condition(one.get("value1"), one.get("operation", "equal"), one.get("value2"), said, "conditions")
            for kind in ("string", "number", "boolean", "dateTime")
            for one in as_list(as_dict(p.get("conditions")).get(kind)) if isinstance(one, dict)]
    return rows, "any" if p.get("combineOperation") == "any" else "all"


def _if(p: dict[str, Any], version: float, said: Said) -> Made:
    rows, combine = _conditions(p, version, said)
    return Made("if", {"conditions": rows, "combine": combine}, outputs=("true", "false"))


def _filter(p: dict[str, Any], version: float, said: Said) -> Made:
    rows, combine = _conditions(p, version, said)
    return Made("filter", {"conditions": rows, "combine": combine})


def _switch(p: dict[str, Any], version: float, said: Said) -> Made | None:
    if version < 3 or p.get("mode", "rules") != "rules":
        return None
    rules = [as_list(as_dict(as_dict(rule).get("conditions")).get("conditions")) for rule in
             as_list(as_dict(p.get("rules")).get("values"))]
    if not rules or len(rules) > MAX_CASES or any(len(rule) != 1 or not isinstance(rule[0], dict) for rule in rules) \
            or len({json.dumps(rule[0].get("leftValue")) for rule in rules}) != 1:
        return None  # rules on different values, or of several conditions: no Switch of one value
    cases = []
    for number, (one,) in enumerate(rules, start=1):
        row = _condition(one.get("leftValue"), as_dict(one.get("operator")).get("operation"), one.get("rightValue"),
                         said, "cases")
        cases.append({"id": str(number), "operator": row["operator"], "value": row["right"]})
    options = as_dict(p.get("options"))
    fallback = options.get("fallbackOutput", "none")
    if fallback not in ("none", "extra"):
        said.dropped.append("fallbackOutput")
    said.rest(options, ("fallbackOutput",), "options.")
    ids = tuple(case["id"] for case in cases)
    return Made("switch", {"value": said.text(rules[0][0].get("leftValue"), "value"), "cases": cases,
                           "other": fallback == "extra"}, outputs=ids + (("other",) if fallback == "extra" else ()))


def _set_value(value: Any, said: Said, name: str) -> str:
    if isinstance(value, str):
        return said.text(value, name)
    return "{{ " + json.dumps(value) + " }}"


def _set_fields(rows: list[Any], said: Said) -> list[dict[str, str]]:
    named = [(str(one.get("name", "")), one.get("value", "")) for one in rows if isinstance(one, dict)]
    return [{"name": name, "value": _set_value(value, said, name)} for name, value in named]


def _set(p: dict[str, Any], version: float, said: Said) -> Made | None:
    if version >= 3:
        if p.get("mode", "manual") != "manual":
            return None
        rows = _set_fields(as_list(as_dict(p.get("assignments")).get("assignments")), said)
        keep = p.get("includeOtherFields", as_dict(p.get("options")).get("includeOtherFields", False))
        return Made("set", {"fields": rows, "keep_others": keep is True})
    values = as_dict(p.get("values"))
    rows = _set_fields([one for kind in ("string", "number", "boolean") for one in as_list(values.get(kind))], said)
    return Made("set", {"fields": rows, "keep_others": not p.get("keepOnlySet", False)})


def _item_file(made: Made, param: str, named: Any, said: Said) -> None:
    """A param naming a file of the item, n8n's name kept for flowyard/foreign/after.py to rename."""
    made.params[param] = said.text(named, param)
    made.file_params[param] = named


def _form(p: dict[str, Any], made: Made, said: Said) -> None:
    """A form (plan 80): urlencoded, or multipart with one file of the item (the first; more are said)."""
    made.params["send_as"] = "form"
    fields = {}
    for row in as_list(as_dict(p.get("bodyParameters")).get("parameters")):
        if not isinstance(row, dict):
            continue
        if row.get("parameterType") == "formBinaryData":
            if "send_file" in made.params:
                said.dropped.append(f"bodyParameters: {row.get('name', '')}")
                continue
            _item_file(made, "send_file", row.get("inputDataFieldName", "data"), said)
        else:
            fields[str(row.get("name", ""))] = said.text(row.get("value", ""), "body")
    made.params["body"] = fields


def _secrets_out(made: Made, said: Said) -> None:
    """A value typed under a secret's name (the address's query, body, headers, query) becomes {{ secret }}: the first
    such value; another one is left and said."""
    found: list[str] = []
    places: list[str] = []
    others: list[str] = []

    def typed(name: Any, value: Any) -> bool:
        return isinstance(value, str) and bool(value) and "{{" not in value and names_a_secret(name)

    def out(name: str, value: str) -> str:
        if not found:
            found.append(value)
        if value != found[0]:
            others.append(name)
            return value
        places.append(name)
        return "{{ secret }}"

    def walked(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: out(str(key), one) if typed(key, one) else walked(one) for key, one in value.items()}
        if isinstance(value, list):
            return [walked(one) for one in value]
        return value

    address, mark, query = made.params["url"].partition("?")
    parts = [part.partition("=") for part in query.split("&")]  # {{ }} with an & in it is typed no secret
    made.params["url"] = address + mark + "&".join(
        name + sign + (out(name, value) if typed(name, value) else value) for name, sign, value in parts)
    if "body" in made.params:
        made.params["body"] = walked(made.params["body"])
    for name in ("headers", "query"):
        for row in made.params.get(name, []):
            if typed(row["name"], row["value"]):
                row["value"] = out(row["name"], row["value"])
    for sentence, names in ((SECRET_OUT, places), (SECRET_LEFT, others)):
        if names:
            said.sentences.append((sentence, {"fields": ", ".join(dict.fromkeys(names))}))


def _http_body(p: dict[str, Any], made: Made, said: Said) -> None:
    kind = p.get("contentType", "json")
    if kind in ("form-urlencoded", "multipart-form-data"):
        _form(p, made, said)
    elif kind == "binaryData":  # a file of the item as the body
        _item_file(made, "send_file", p.get("inputDataFieldName", "data"), said)
    elif kind == "raw" and "json" in str(p.get("rawContentType", "")).lower():
        made.params["body"] = json_template(said.x(p.get("body", ""), "body"))
    elif kind != "json":
        said.dropped.append(f"contentType: {kind}")
    elif p.get("specifyBody", "keypair") == "json":
        made.params["body"] = json_template(said.x(p.get("jsonBody", ""), "body"))
    else:
        made.params["body"] = {row["name"]: row["value"]
                               for row in _pairs(as_dict(p.get("bodyParameters")).get("parameters"), said, "body")}


ANSWERS = {"file": "file", "text": "text", "json": "json"}


def _http(p: dict[str, Any], version: float, said: Said) -> Made:
    method = p.get("method", p.get("requestMethod", "GET"))
    made = Made("httpRequest", {"method": _method(method, (*METHODS, "HEAD"), said),
                                "url": said.text(p.get("url", ""), "url")})
    if version < 3:
        said.dropped.append("options")
        return made
    for send, specify, given, name in (("sendQuery", "specifyQuery", "queryParameters", "query"),
                                       ("sendHeaders", "specifyHeaders", "headerParameters", "headers")):
        if p.get(send):
            if p.get(specify, "keypair") == "keypair":
                made.params[name] = _pairs(as_dict(p.get(given)).get("parameters"), said, name)
            else:
                said.dropped.append(name)
    if p.get("sendBody"):
        _http_body(p, made, said)
    options = dict(as_dict(p.get("options")))
    if options.pop("allowUnauthorizedCerts", False) is True:
        made.params["ignore_certificate"] = True
    if "timeout" in options:
        made.params["timeout_seconds"] = whole(whole(options.pop("timeout"), 0, 10**9, 30000) / 1000, 1, 300, 30)
    answer = as_dict(as_dict(options.pop("response", {})).get("response"))
    if answer.get("neverError"):
        made.params["fail_on_status"] = False
    if answer.get("responseFormat") in ANSWERS:
        made.params["response"] = ANSWERS[answer["responseFormat"]]
        if answer["responseFormat"] == "file":
            made.answer_file = answer.get("outputPropertyName", "data")
    said.rest(answer, ("neverError", "responseFormat", "outputPropertyName"), "options.response.")
    said.rest(options, (), "options.")
    _secrets_out(made, said)
    return made


def _compression(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    operation = p.get("operation", "decompress")
    if operation == "decompress":  # n8n unpacks zip and gzip alike; Flowyard's unzip names the files by their names
        made = Made("compression", {"operation": "unzip"})
        said.rest(p, ("operation", "binaryPropertyName"))
    elif operation == "compress" and p.get("outputFormat", "zip") in ("zip", "gzip"):
        made = Made("compression", {"operation": p.get("outputFormat", "zip"),
                                    "into": str(p.get("binaryPropertyOutput") or "data")})
        if p.get("fileName"):
            made.params["file_name"] = said.text(p["fileName"], "file_name")
        said.rest(p, ("operation", "outputFormat", "binaryPropertyName", "binaryPropertyOutput", "fileName"))
    else:
        return None
    _item_file(made, "files", p.get("binaryPropertyName", "data"), said)
    return made


def _code(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("language", "javaScript") != "javaScript":
        return None
    said.sentences.append((CODE_CHECK, {}))
    return Made("code", {"mode": "each" if p.get("mode") == "runOnceForEachItem" else "all",
                         "code": str(p.get("jsCode", ""))})


def _function(each: bool) -> Mapper:
    def mapped(p: dict[str, Any], _v: float, said: Said) -> Made:
        said.sentences.append((CODE_CHECK, {}))
        return Made("code", {"mode": "each" if each else "all",
                             "code": str(p.get("functionItemCode" if each else "functionCode", ""))})
    return mapped


UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}


def _wait(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("resume", "timeInterval") != "timeInterval" or p.get("unit", "hours") not in UNITS:
        return None
    seconds = whole(p.get("amount", 1), 0, 10**9, 1) * UNITS[p.get("unit", "hours")]
    if seconds > 300:
        said.sentences.append((WAIT_CUT, {"seconds": seconds}))
    return Made("wait", {"seconds": max(1, min(300, seconds))})


def _merge(p: dict[str, Any], _v: float, _said: Said) -> Made | None:
    mode = p.get("mode", "append")
    if whole(p.get("numberInputs"), 2, 99, 2) != 2:
        return None
    if mode == "append":
        made = {"mode": "append"}
    elif mode == "mergeByIndex" or (mode == "combine" and p.get("combineBy", p.get("combinationMode"))
                                    in ("combineByPosition", "mergeByPosition")):
        made = {"mode": "position"}
    else:
        pairs = [one for one in as_list(as_dict(p.get("mergeByFields")).get("values")) if isinstance(one, dict)]
        first, second = ((pairs[0].get("field1"), pairs[0].get("field2")) if len(pairs) == 1 else
                         (p.get("propertyName1"), p.get("propertyName2")))
        if mode not in ("combine", "mergeByKey") or not first or first != second:
            return None
        made = {"mode": "field", "field": str(first)}
    return Made("merge", made, inputs=("a", "b"))


def _respond(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    body = {"firstIncomingItem": "first_item", "allIncomingItems": "all_items", "text": "text", "json": "json",
            "noData": "empty"}.get(p.get("respondWith", "firstIncomingItem"))
    if body is None:
        return None
    params: dict[str, Any] = {"body": body}
    if body == "text":
        params["text"] = said.text(p.get("responseBody", ""), "text")
    elif body == "json":
        given = said.x(p.get("responseBody", "{}"), "json")
        try:
            params["json"] = strict_json.loads(given) if isinstance(given, str) and "{{" not in given else given
        except ValueError:
            params["json"] = given
    options = as_dict(p.get("options"))
    if "responseCode" in options:
        params["code"] = whole(options["responseCode"], 100, 599, 200)
    headers = as_dict(options.get("responseHeaders")).get("entries")
    if headers:
        params["headers"] = _pairs(headers, said, "headers")
    return Made("respondToWebhook", params)


def _email(p: dict[str, Any], _v: float, said: Said) -> Made:
    options = as_dict(p.get("options"))
    params = {"to": said.text(p.get("toEmail", ""), "to"), "subject": said.text(p.get("subject", ""), "subject")}
    for name, key in (("cc", "ccEmail"), ("bcc", "bccEmail")):
        if p.get(key) or options.get(key):
            params[name] = said.text(p.get(key) or options.get(key), name)
    form = p.get("emailFormat", "both" if p.get("html") and p.get("text") else "html" if p.get("html") else "text")
    if form in ("text", "both"):
        params["text"] = said.text(p.get("text", ""), "text")
    if form in ("html", "both"):
        params["html"] = said.text(p.get("html", ""), "html")
    said.dropped.extend(name for name in ("fromEmail", "attachments") if p.get(name) or options.get(name))
    return Made("sendEmail", params)


def _stop(p: dict[str, Any], _v: float, said: Said) -> Made:
    if p.get("errorType", "errorMessage") != "errorMessage":
        said.dropped.append("errorObject")
    return Made("stopAndError", {"message": said.text(p.get("errorMessage", ""), "message")}, outputs=())


def _split_out(p: dict[str, Any], _v: float, said: Said) -> Made:
    include = p.get("include", "noOtherFields")
    if include == "selectedOtherFields":
        said.dropped.append("fieldsToInclude")
    return Made("splitOut", {"field": said.text(p.get("fieldToSplitOut", ""), "field"),
                             "keep_other": include != "noOtherFields"})


def _limit(p: dict[str, Any], _v: float, _said: Said) -> Made:
    return Made("limit", {"count": whole(p.get("maxItems", 1), 1, 10**6, 1),
                          "keep": "last" if p.get("keep") == "lastItems" else "first"})


def _from_file(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    """Extract from File: a file to base64 text (n8n's operation is spelled binaryToPropery), CSV, JSON or text."""
    form = {"binaryToPropery": "base64", "binaryToProperty": "base64", "csv": "csv", "fromJson": "json",
            "text": "text"}.get(p.get("operation", "csv"))
    if form is None:
        return None
    made = Made("fromFile", {"format": form})
    _item_file(made, "file", p.get("binaryPropertyName", "data"), said)
    if form in ("base64", "text"):
        made.params["into"] = said.text(p.get("destinationKey", "data"), "into")
    options = dict(as_dict(p.get("options")))
    if form == "csv" and options.get("delimiter"):
        made.params["delimiter"] = str(options.pop("delimiter"))
    said.rest(options, (), "options.")
    said.rest(p, ("operation", "binaryPropertyName", "destinationKey", "options"))
    return made


def _to_file(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    options = dict(as_dict(p.get("options")))
    if p.get("operation") == "toBinary":  # a field of base64 text to a file (plan 80)
        made = Made("toFile", {"format": "base64", "field": said.text(p.get("sourceProperty", ""), "field"),
                               "into": str(p.get("binaryPropertyName") or "data")})
        if options.get("fileName"):
            made.params["file_name"] = said.text(options.pop("fileName"), "file_name")
        said.rest(options, ("mimeType",), "options.")
        return made
    form = {"csv": "csv", "toJson": "json", "toText": "text"}.get(p.get("operation", "csv"))
    if form is None:
        return None
    params: dict[str, Any] = {"format": form, "into": str(p.get("binaryPropertyName") or "data")}
    if options.get("fileName"):
        params["file_name"] = said.text(options.pop("fileName"), "file_name")
    if form == "csv" and options.get("delimiter"):
        params["delimiter"] = str(options.pop("delimiter"))
    if form == "text":
        params["field"] = said.text(p.get("sourceProperty", ""), "field")
    options.pop("format", None)  # pretty JSON: how it looks only
    if p.get("mode", "once") != "once":
        said.dropped.append("mode")
    said.rest(options, (), "options.")
    return Made("toFile", params)


def _loop(p: dict[str, Any], version: float, said: Said) -> Made | None:
    if version < 3:
        return None
    said.rest(as_dict(p.get("options")), (), "options.")
    return Made("loop", {"batch_size": whole(p.get("batchSize", 1), 1, 10**6, 1)}, outputs=("done", "batch"))


def _plain(kind: str, trigger: bool = False) -> Mapper:
    def mapped(_p: dict[str, Any], _v: float, _said: Said) -> Made:
        return Made(kind, {}, inputs=() if trigger else ("main",))
    return mapped


MAPPERS: dict[str, Mapper] = {
    "manualTrigger": _plain("manualTrigger", True), "webhook": _webhook, "scheduleTrigger": _schedule,
    "telegram": _telegram, "ssh": _ssh, "if": _if, "filter": _filter, "switch": _switch, "set": _set,
    "httpRequest": _http, "code": _code, "function": _function(False), "functionItem": _function(True),
    "noOp": _plain("noOp"), "wait": _wait,
    "merge": _merge, "respondToWebhook": _respond, "emailSend": _email, "stopAndError": _stop,
    "splitOut": _split_out, "limit": _limit, "convertToFile": _to_file, "splitInBatches": _loop,
    "errorTrigger": _plain("errorTrigger", True), "executeWorkflowTrigger": _plain("calledByWorkflow", True),
    "compression": _compression, "extractFromFile": _from_file,
}
