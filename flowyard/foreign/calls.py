# SPDX-License-Identifier: AGPL-3.0-or-later
"""n8n's calls of the web (plan 79) as Flowyard's: HTTP Request and GraphQL, and no secret typed into one. The format is the
export's; nothing of n8n's code or texts."""
from __future__ import annotations

import math
from typing import Any
from urllib.parse import unquote_plus

from ..i18n_keys import N_
from ..nodes.values import as_dict, as_list, text
from .expressions import by_expression
from .made import Made, Mapper, NoStep, Said, item_file, listed, pairs
from .texts import MARK, marked
from .typed import Put, Typed, named_in, replaced, without_sign_in

SECRET_OUT = N_("From n8n: a password was typed into {fields}; the call puts its Secret credential there now: make "
                "one of it, with its hosts, and choose it for the step.")
SECRET_LEFT = N_("From n8n: {fields} may be another password typed into the call, and a step takes one: it stays in the "
                 "workflow. Put it into a credential for signing in, or into a variable.")
SECRET_GONE = N_("From n8n: a password was typed into {fields}; it did not come along. Put it into a credential for signing in, "
                 "or into a variable, and use it here.")
WITHOUT = {"query": N_("here the call would go out without its query"), "headers": N_("here the call would go out without its headers"),
           "body": N_("here the call would go out without its body")}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
FORMS = ("form-urlencoded", "multipart-form-data")
ANSWERS = {"file", "text", "json"}
# the settings of the query and of the headers: whether they go out, how they are given, as rows, as one JSON text; before version 3 the
# last two alone
PARTS = {"query": ("sendQuery", "specifyQuery", "queryParameters", "jsonQuery"),
         "headers": ("sendHeaders", "specifyHeaders", "headerParameters", "jsonHeaders")}
PARTS_BEFORE = {"query": ("queryParametersUi", "queryParametersJson"), "headers": ("headerParametersUi", "headerParametersJson")}


def method_of(given: Any, known: tuple[str, ...], said: Said, more: Any = ()) -> str:
    """The method, or GET for one no step here has, which is said: OPTIONS became GET without a word (audit of 24. 12.
    2026)."""
    said.dropped.extend(f"method: {one}" for one in ([] if given in known else [given]) + list(more))
    return given if given in known else "GET"


# --- secrets ----------------------------------------------------------------------------------------------------------

def _without_sign_in(made: Made, said: Said) -> None:
    """A name and a password in the address itself: they do not come along."""
    made.params["url"], gone = without_sign_in(made.params["url"])
    if gone:
        said.say(SECRET_GONE, fields="url")


def _replace_typed(made: Made, put: Put) -> None:
    """Each secret typed into the call (its address, body, variables, headers, query) as `put` gives it."""
    def walked(value: Any, name: str) -> Any:
        if isinstance(value, dict):
            return {key: walked(one, under) for key, one, under in named_in(value, name)}
        if isinstance(value, list):
            return [walked(one, name) for one in value]
        return replaced(value, put, under=name, how="json") if isinstance(value, str) else value

    made.params["url"] = replaced(made.params["url"], put, how="url")
    for name in ("body", "variables"):
        if made.params.get(name) is not None:
            made.params[name] = walked(made.params[name], "")
    for name in ("headers", "query"):
        for row in made.params[name] if isinstance(made.params.get(name), list) else ():
            row["value"] = walked(row["value"], row["name"])


def _say(said: Said, sentence: str, names: list[str]) -> None:
    if names:
        said.say(sentence, fields=listed(names))


def _secrets_out(made: Made, said: Said) -> None:
    """A typed secret of an HTTP Request becomes {{ secret }}: the first such value; another one is left and said."""
    secret: str | None = None
    places: list[str] = []
    others: list[str] = []

    def out(one: Typed) -> str | None:
        nonlocal secret
        if not one.part:
            secret = secret or one.value
        if one.part or one.value != secret:
            others.append(one.name or "url")
            return None
        places.append(one.name or "url")
        return "secret" if one.code else "{{ secret }}"

    _without_sign_in(made, said)
    _replace_typed(made, out)
    _say(said, SECRET_OUT, places)
    _say(said, SECRET_LEFT, others)


def _secrets_gone(made: Made, said: Said) -> None:
    """A step without a {{ secret }} of its own: a typed one does not come along."""
    places: list[str] = []

    def out(one: Typed) -> str | None:
        if one.part:  # it is said with those that stay (__init__.py)
            return None
        places.append(one.name or "url")
        return '""' if one.code else ""

    _without_sign_in(made, said)
    _replace_typed(made, out)
    _say(said, SECRET_GONE, places)


# --- HTTP Request -----------------------------------------------------------------------------------------------------

def _without(what: str) -> NoStep:
    """A call never goes out without a part of it: DELETE /orders?status=old was DELETE /orders (review of plan 89)."""
    return NoStep(WITHOUT[what])


def _json(given: Any, said: Said, what: str) -> Any:
    """JSON written as a text with {{ }} in it. No name an expression gives is worked out in one; what is no JSON is refused there
    too."""
    try:
        found = said.data(given, what)
    except ValueError:
        raise _without(what) from None
    if _has_a_name_by_expression(found):
        raise _without(what)
    return found


def _has_a_name_by_expression(value: Any) -> bool:
    if isinstance(value, dict):
        return any("{{" in name or _has_a_name_by_expression(one) for name, one in value.items())
    return isinstance(value, list) and any(map(_has_a_name_by_expression, value))


def _object(given: Any, said: Said, what: str) -> dict[str, str]:
    """An object written as JSON, each of its values one text: a query, headers, a form."""
    if given in (None, "", "="):
        return {}
    found = _json(given, said, what)
    if not isinstance(found, dict) or any(isinstance(value, (dict, list)) for value in found.values()):
        raise _without(what)
    return {name: text(value) for name, value in found.items()}


def _rows(named: dict[str, str]) -> list[dict[str, str]]:
    return [{"name": name, "value": value} for name, value in named.items()]


def _field(row: dict[str, Any], said: Said) -> dict[str, str]:
    """A field of a body."""
    if by_expression(name := row.get("name", "")):
        raise _without("body")
    return {str(name): said.text(row.get("value", ""), "body")}


def _form_of_text(given: Any, said: Said) -> dict[str, str]:
    """A form written as one text: a=1&b=2."""
    lead, words = ("=", given[1:]) if by_expression(given) else ("", str(given or ""))
    plain, back = marked(words)
    fields = {}
    for part in filter(None, plain.split("&")):
        name, _sign, value = part.partition("=")
        if MARK.search(name):  # one expression gives it all
            raise _without("body")
        fields[unquote_plus(name)] = said.text(lead + back(unquote_plus(value)), "body")
    return fields


def _form_of_rows(rows: list[Any], made: Made, said: Said) -> dict[str, str]:
    """The fields of a form; its file goes to the step's own setting."""
    fields: dict[str, str] = {}
    for row in map(as_dict, rows):
        if row.get("parameterType") != "formBinaryData":
            fields |= _field(row, said)
        elif "send_file" in made.params or by_expression(row.get("name")):  # a form takes one file here
            raise _without("body")
        else:
            item_file(made, "send_file", row.get("inputDataFieldName", "data"), said)
            made.params["file_part"] = str(row.get("name", ""))
    return fields


def _sent(kind: str, p: dict[str, Any], rows: list[Any], written: Any, made: Made, said: Said) -> None:
    """The body. `rows`: its fields, or `written`: the whole of it as one JSON text."""
    if kind == "binaryData":  # a file of the item as the body
        item_file(made, "send_file", p.get("inputDataFieldName", "data"), said)
    elif kind in FORMS:
        fields = _form_of_rows(rows, made, said) if written is None else _object(written, said, "body")
        made.params |= {"send_as": "form", "body": fields}
    elif written is None:
        fields = {}
        for row in rows:
            if isinstance(row, dict):
                fields |= _field(row, said)
        made.params["body"] = fields
    elif written not in ("", "="):
        made.params["body"] = _json(written, said, "body")


def _answered(made: Made, kind: Any, named: Any, whole_answer: bool, said: Said) -> None:
    """What the answer is called there. Its body is the item, there and here; but a text stands under a name, "data" unless it
    has another, and the whole answer has other names."""
    named = said.text(named or "data", "response")
    if kind not in ("text", "json"):
        made.files["*"] = "file"  # the only one it gives, whatever its name was
    if whole_answer:
        del made.params["give"]
        made.names |= {"statusCode": "status", "statusMessage": None}
    if kind not in ("file", "json") and (whole_answer or named != "data"):
        made.names[named] = "body" if whole_answer else "data"


def _body_now(p: dict[str, Any], made: Made, said: Said) -> None:
    kind, how = p.get("contentType", "json"), p.get("specifyBody", "keypair")
    if kind == "raw":
        if "json" not in str(p.get("rawContentType", "")).lower():  # no step here sends a text as it is
            raise _without("body")
        _sent("json", p, [], p.get("body", ""), made, said)
    elif how == "string":
        made.params |= {"send_as": "form", "body": _form_of_text(p.get("body", ""), said)}
    else:
        written = p.get("jsonBody", "") if how == "json" else None
        _sent(kind, p, as_list(as_dict(p.get("bodyParameters")).get("parameters")), written, made, said)


def _now(p: dict[str, Any], options: dict[str, Any], made: Made, said: Said) -> None:
    """What the call sends and how its answer is taken, as the node has it since its version 3; `options`: those taken go out."""
    for name, (send, how, as_rows, as_json) in PARTS.items():
        if not p.get(send):
            continue
        # the one not in use is not asked for, so it is said (made.Given)
        if p.get(how, "keypair") == "keypair":
            rows = pairs(as_dict(p.get(as_rows)).get("parameters"), said, name)
        else:
            rows = _rows(_object(p.get(as_json), said, name))
        if rows:
            made.params[name] = rows
    if p.get("sendBody"):
        _body_now(p, made, said)
    answer = as_dict(as_dict(options.pop("response", {})).get("response"))
    if answer.get("neverError"):
        made.params["fail_on_status"] = False
    if answer.get("responseFormat") in ANSWERS:
        made.params["response"] = answer["responseFormat"]
    _answered(made, answer.get("responseFormat"), answer.get("outputPropertyName"), answer.get("fullResponse") is True, said)
    said.rest(answer, ("neverError", "responseFormat", "outputPropertyName", "fullResponse"), "options.response.")


def _before(p: dict[str, Any], options: dict[str, Any], made: Made, said: Said) -> None:
    """The same before version 3: each part as rows, or all of them as JSON."""
    all_as_json = p.get("jsonParameters") is True
    for name, (as_rows, as_json) in PARTS_BEFORE.items():
        if all_as_json:
            rows = _rows(_object(p.get(as_json), said, name))
        else:
            rows = pairs(as_dict(p.get(as_rows)).get("parameter"), said, name)
        if rows:
            made.params[name] = rows
    kind, written = options.pop("bodyContentType", "json"), p.get("bodyParametersJson") if all_as_json else None
    fields = as_list(as_dict(p.get("bodyParametersUi")).get("parameter")) if not all_as_json else []
    if p.get("sendBinaryData") is True:
        item_file(made, "send_file", p.get("binaryPropertyName", "data"), said)
    elif written or fields:
        if kind == "raw" and "json" not in str(options.pop("bodyContentCustomMimeType", "")).lower():
            raise _without("body")
        _sent("json" if kind == "raw" else kind, p, fields, written, made, said)
    if options.pop("ignoreResponseCode", False) is True:
        made.params["fail_on_status"] = False
    if p.get("allowUnauthorizedCerts") is True:
        made.params["ignore_certificate"] = True
    form = p.get("responseFormat", "json")
    _answered(made, "text" if form == "string" else form, p.get("dataPropertyName"), options.pop("fullResponse", False) is True, said)


def _http(p: dict[str, Any], version: float, said: Said) -> Made:
    method = p.get("method", p.get("requestMethod", "GET"))
    made = Made("httpRequest", {"method": method_of(method, (*METHODS, "HEAD"), said), "url": said.text(p.get("url", ""), "url"),
                                "give": "body"})
    options = dict(as_dict(p.get("options")))
    if options.pop("allowUnauthorizedCerts", False) is True:
        made.params["ignore_certificate"] = True
    if "timeout" in options:
        # in milliseconds there; never less than was asked
        given = said.number(options.pop("timeout"), 0, 300_000, 30_000, "options.timeout", "timeout_seconds", unit="/ 1000")
        made.params["timeout_seconds"] = given if isinstance(given, str) else max(1, math.ceil(given / 1000))
    (_before if version < 3 else _now)(p, options, made, said)
    said.rest(options, (), "options.")
    _secrets_out(made, said)
    return made


def _graphql(p: dict[str, Any], _v: float, said: Said) -> Made:
    made = Made("graphql", {"url": said.text(p.get("endpoint", ""), "url"),
                            "query": said.template(p.get("query", ""), "query")}, within="graphql")
    if p.get("variables"):
        made.params["variables"] = _json(p["variables"], said, "body")
    for name, ours in (("requestMethod", "POST"), ("requestFormat", "json"), ("responseFormat", "json")):  # as it goes here
        if (theirs := p.get(name, ours)) != ours:
            said.dropped.append(f"{name}: {theirs}")
    if p.get("operationName"):
        made.params["operation_name"] = said.text(p["operationName"], "operation_name")
    _secrets_gone(made, said)
    return made


MAPPERS: dict[str, Mapper] = {"httpRequest": _http, "graphql": _graphql}
