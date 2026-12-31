# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of a workflow exported from n8n (plan 79) as Flowyard's: one mapper a type, from the parameters its file
holds to a step of Flowyard with its outputs and inputs in n8n's order. A mapper gives None when the node does what no
step here does (in that version or that mode): it then becomes a placeholder (flowyard/foreign/__init__.py).

The format is the export's, for interoperability (the owner, 11. 12. 2026: a direct link with n8n, its own export);
nothing of n8n's code or texts is taken."""
from __future__ import annotations

import shlex
from typing import Any

from ..engine import loops
from ..i18n_keys import N_
from ..nodes.data import MAX_ITEMS
from ..nodes.values import as_dict, as_list
from . import conditions
from .made import Made, Mapper, Said, item_file, pairs, rows_of, whole

WAIT_CUT = N_("From n8n: a Wait of {seconds} s became 300 s, the longest here.")
WAIT_LONGEST = N_("From n8n: a Wait here takes 300 s at most. A longer one fails the run.")
CODE_CHECK = N_("From n8n: check the code. There an item holds its data under json; here the code gets and returns "
                "the data itself.")
ELEMENTS = N_("From n8n: check what the next steps read: here an element's own fields stand beside the other fields kept.")
SAME_HERE = N_("From n8n: here the number 5 and the text “5” are the same when items are paired; there they were not.")
MAX_CASES = 25  # Switch's cases at most (nodes/flow.py; code review of 1.2.0)
FILES = 20  # of an archive or a mail, whose names there are numbers
COLUMNS = 50  # of a table without a header


def _telegram(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("resource", "message") != "message" or p.get("operation", "sendMessage") != "sendMessage":
        return None
    more = dict(as_dict(p.get("additionalFields")))
    params = {"chat_id": said.text(p.get("chatId", ""), "chat_id"), "text": said.text(p.get("text", ""), "text")}
    # a message is the older Markdown there unless it says otherwise; the newer one wants many signs written with a backslash
    params["format"] = {"HTML": "html", "MarkdownV2": "markdown"}.get(more.pop("parse_mode", ""), "markdown_old")
    if more.pop("disable_notification", False):
        params["silent"] = True
    said.rest(more, (), "additionalFields.")
    return Made("telegramSend", params, names={"result.message_id": "telegram.message_id", "result.chat.id": "telegram.chat_id",
                                               "result": None, "ok": None}, more=True)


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
    # there a command that fails is no error: its exit code is for the next step to look at
    return Made("ssh", {"command": command, "fail_on_error": False}, more=True, names={
        "stdout": "command.output", "stderr": "command.errors", "code": "command.exit_code", "signal": None})


def _if(p: dict[str, Any], version: float, said: Said) -> Made:
    rows, combine = conditions.conditions(p, version, said)
    return Made("if", {"conditions": rows, "combine": combine}, outputs=("true", "false"), adds=())


def _filter(p: dict[str, Any], version: float, said: Said) -> Made:
    rows, combine = conditions.conditions(p, version, said)
    return Made("filter", {"conditions": rows, "combine": combine}, adds=())


def _switch(p: dict[str, Any], version: float, said: Said) -> Made | None:
    if version < 3 or p.get("mode", "rules") != "rules":
        return None
    options = as_dict(p.get("options"))
    rules = [conditions.newer(as_dict(as_dict(rule).get("conditions")), options, said, "cases", of_one_value=True)
             for rule in as_list(as_dict(p.get("rules")).get("values"))]
    if not rules or len(rules) > MAX_CASES or any(len(rule) != 1 for rule in rules) or len({rule[0]["left"] for rule in rules}) != 1:
        return None  # rules on different values, or of several conditions: no Switch of one value
    cases = [{"id": str(number), "operator": row["operator"], "value": row["right"]} for number, (row,) in enumerate(rules, start=1)]
    fallback = options.get("fallbackOutput", "none")
    if fallback not in ("none", "extra"):
        said.dropped.append("fallbackOutput")
    said.rest(options, ("fallbackOutput", *conditions.OPTIONS), "options.")
    ids = tuple(case["id"] for case in cases)
    return Made("switch", {"value": rules[0][0]["left"], "cases": cases,
                           "other": fallback == "extra"}, outputs=ids + (("other",) if fallback == "extra" else ()), adds=())


def _compression(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    operation = p.get("operation", "decompress")
    if operation == "decompress":  # n8n unpacks zip and gzip alike; Flowyard's unzip names the files by their names
        made = Made("compression", {"operation": "unzip"})
        prefix = str(p.get("outputPrefix") or "file_")
        made.files = {f"{prefix}{number}": None for number in range(FILES)}
    elif operation == "compress" and p.get("outputFormat", "zip") in ("zip", "gzip"):
        made = Made("compression", {"operation": p.get("outputFormat", "zip"),
                                    "into": str(p.get("binaryPropertyOutput") or "data")})
        made.files = {made.params["into"]: made.params["into"]}
        if p.get("fileName"):
            made.params["file_name"] = said.text(p["fileName"], "file_name")
    else:
        return None
    item_file(made, "files", p.get("binaryPropertyName", "data"), said)
    made.adds = ()
    return made


def _code(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("language", "javaScript") != "javaScript":
        return None
    said.say(CODE_CHECK)
    return Made("code", {"mode": "each" if p.get("mode") == "runOnceForEachItem" else "all",
                         "code": str(p.get("jsCode", ""))})


def _function(each: bool) -> Mapper:
    def mapped(p: dict[str, Any], _v: float, said: Said) -> Made:
        said.say(CODE_CHECK)
        return Made("code", {"mode": "each" if each else "all",
                             "code": str(p.get("functionItemCode" if each else "functionCode", ""))})
    return mapped


UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}


def _wait(p: dict[str, Any], version: float, said: Said) -> Made | None:
    amount, usual = (5, "seconds") if version >= 1.1 else (1, "hours")  # what is not in the file is as it is there
    unit = p.get("unit", usual)
    if p.get("resume", "timeInterval") != "timeInterval" or unit not in UNITS:
        return None
    seconds = said.number(p.get("amount"), 0, 10**9, amount, "amount", "seconds", unit=f"* {UNITS[unit]}" if UNITS[unit] > 1 else "")
    if isinstance(seconds, str):
        said.say(WAIT_LONGEST)
        return Made("wait", {"seconds": seconds}, adds=())
    seconds *= UNITS[unit]
    if seconds > 300:
        said.say(WAIT_CUT, seconds=seconds)
    return Made("wait", {"seconds": min(300, seconds)}, adds=())


# how two inputs are put together: which items without a partner stay
JOINS = {"keepMatches": "drop", "keepEverything": "both", "enrichInput1": "a", "enrichInput2": "b"}
BY_INDEX = {"left": "a", "inner": "drop", "outer": "both"}  # of the first version
BY_POSITION = ("combineByPosition", "mergeByPosition", "mergeByIndex")


def _unpaired(by: Any, p: dict[str, Any], options: dict[str, Any]) -> str | None:
    """Which items without a partner stay; None for a way to put two inputs together that no step here has."""
    if by in ("combineByPosition", "mergeByPosition"):
        return "both" if options.get("includeUnpaired") is True else "drop"
    if by == "mergeByIndex":
        return BY_INDEX.get(p.get("join", "left"))
    if by == "mergeByKey":
        return "a"
    if by in ("combineByFields", "mergeByFields") and p.get("outputDataFrom", "both") == "both":
        return JOINS.get(p.get("joinMode", "keepMatches"))
    return None


def _merge(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    mode, options = p.get("mode", "append"), as_dict(p.get("options"))
    if whole(p.get("numberInputs"), 2, 99, 2) != 2:
        return None
    by = p.get("combineBy", p.get("combinationMode", "combineByFields")) if mode == "combine" else mode
    rows = rows_of(p, "mergeByFields", "values")
    first, second = (rows[0].get("field1"), rows[0].get("field2")) if len(rows) == 1 else (p.get("propertyName1"), p.get("propertyName2"))
    if by == "append":
        return Made("merge", {"mode": "append"}, inputs=("a", "b"), adds=())
    kept = _unpaired(by, p, options)
    if kept is None:
        return None
    clash = as_dict(as_dict(options.get("clashHandling")).get("values")).get("resolveClash", "preferInput2")
    if clash not in ("preferInput2", "preferLast"):
        said.dropped.append(f"options.clashHandling: {clash}")
    said.rest(options, ("includeUnpaired", "multipleMatches", "clashHandling", "fuzzyCompare", "disableDotNotation"), "options.")
    params = {"mode": "position", "unpaired": kept, "objects": True}  # there objects of both are put together
    if by not in BY_POSITION:
        if not first or first != second:
            return None
        if options.get("fuzzyCompare") is not True:
            said.say(SAME_HERE)
        one_match = by == "mergeByKey" or options.get("multipleMatches") == "first"
        params |= {"mode": "field", "field": str(first), "matches": "first" if one_match else "all"}
    return Made("merge", params, inputs=("a", "b"), adds=())  # the fields of both, each where it was


def _respond(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    body = {"firstIncomingItem": "first_item", "allIncomingItems": "all_items", "text": "text", "json": "json",
            "noData": "empty"}.get(p.get("respondWith", "firstIncomingItem"))
    if body is None:
        return None
    params: dict[str, Any] = {"body": body}
    if body == "text":
        params["text"] = said.text(p.get("responseBody", ""), "text")
    elif body == "json":
        params["json"] = said.data(p.get("responseBody", "{}"), "json")
    options = as_dict(p.get("options"))
    if "responseCode" in options:
        params["code"] = said.number(options["responseCode"], 200, 599, 200, "options.responseCode", "code")
    headers = as_dict(options.get("responseHeaders")).get("entries")
    if headers:
        params["headers"] = pairs(headers, said, "headers")
    said.rest(options, ("responseCode", "responseHeaders"), "options.")
    return Made("respondToWebhook", params, adds=())


def _email(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("operation", "send") != "send":  # a question, whose answer the run waits for
        return None
    options = as_dict(p.get("options"))
    said.rest(options, ("ccEmail", "bccEmail", "appendAttribution"), "options.")
    params = {"to": said.text(p.get("toEmail", ""), "to"), "subject": said.text(p.get("subject", ""), "subject")}
    for name, key in (("cc", "ccEmail"), ("bcc", "bccEmail")):
        if p.get(key) or options.get(key):
            params[name] = said.text(p.get(key) or options.get(key), name)
    form = p.get("emailFormat", "both" if p.get("html") and p.get("text") else "html" if p.get("html") else "text")
    if form in ("text", "both"):
        params["text"] = said.text(p.get("text", ""), "text")
    if form in ("html", "both"):
        params["html"] = said.text(p.get("html", ""), "html")
    said.dropped.extend(name for name in ("fromEmail", "attachments") if p.get(name))
    return Made("sendEmail", params, more=True, names={"messageId": "email.message_id", "rejected": "email.refused",
                                                       **dict.fromkeys(("accepted", "response", "envelope", "ehlo", "messageSize", "messageTime"))})


def _stop(p: dict[str, Any], _v: float, said: Said) -> Made:
    if p.get("errorType", "errorMessage") != "errorMessage":
        said.dropped.append("errorObject")
    return Made("stopAndError", {"message": said.text(p.get("errorMessage", ""), "message")}, outputs=())


def _split_out(p: dict[str, Any], _v: float, said: Said) -> Made:
    include, options = p.get("include", "noOtherFields"), as_dict(p.get("options"))
    if include != "noOtherFields":
        said.say(ELEMENTS)
    field = said.text(p.get("fieldToSplitOut", ""), "field")
    ours = field.rpartition(".")[2]  # what is no object stands there under the whole way to the list, or under a name given
    names = {name: ours for name in (field, options.get("destinationFieldName")) if name and name != ours and "{{" not in f"{name}{ours}"}
    said.rest(options, ("destinationFieldName", "disableDotNotation"), "options.")
    return Made("splitOut", {"field": field, "keep_other": include != "noOtherFields"}, names=names)


def _limit(p: dict[str, Any], _v: float, said: Said) -> Made:
    return Made("limit", {"count": said.number(p.get("maxItems"), 1, MAX_ITEMS, 1, "maxItems", "count"),
                          "keep": "last" if p.get("keep") == "lastItems" else "first"}, adds=())


def _from_file(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    """Extract from File: a file to base64 text (n8n's operation is spelled binaryToPropery), CSV, JSON or text."""
    form = {"binaryToPropery": "base64", "binaryToProperty": "base64", "csv": "csv", "fromJson": "json_whole",
            "text": "text"}.get(p.get("operation", "csv"))
    if form is None:
        return None
    made = Made("fromFile", {"format": form})
    item_file(made, "file", p.get("binaryPropertyName", "data"), said)
    if form != "csv":
        made.params["into"] = said.text(p.get("destinationKey", "data"), "into")
    options = dict(as_dict(p.get("options")))
    if form == "csv" and options.get("delimiter"):
        made.params["delimiter"] = str(options.pop("delimiter"))
    if form == "csv" and options.get("headerRow") is False:  # the columns have numbers there, from 0
        made.params["header"] = options.pop("headerRow")
        made.names = {str(number): f"column{number + 1}" for number in range(COLUMNS)}
    said.rest(options, (), "options.")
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


def _loop(p: dict[str, Any], version: float, said: Said) -> Made:
    """Loop Over Items; the first version had the batch alone, the second its outputs the other way round."""
    said.rest(as_dict(p.get("options")), (), "options.")
    outputs = ("batch",) if version < 2 else ("batch", "done") if version < 3 else ("done", "batch")
    usual = 1 if version >= 3 else 10
    size = said.number(p.get("batchSize"), 1, loops.MAX_BATCH, usual, "batchSize", "batch_size")
    return Made("loop", {"batch_size": size}, outputs=outputs, adds=())


def _plain(kind: str, **more: Any) -> Mapper:
    """A step without settings."""
    def mapped(_p: dict[str, Any], _v: float, _said: Said) -> Made:
        return Made(kind, {}, **more)
    return mapped


# what the start On error holds of the run that failed
FAILED = {"execution.error.message": "execution.error", "execution.error.stack": None, "execution.lastNodeExecuted": "execution.error_step",
          "execution.mode": "execution.trigger", "execution.retryOf": None, "trigger": None}
MAPPERS: dict[str, Mapper] = {
    "manualTrigger": _plain("manualTrigger", inputs=()), "start": _plain("manualTrigger", inputs=()),
    "telegram": _telegram, "ssh": _ssh, "if": _if, "filter": _filter, "switch": _switch,
    "code": _code, "function": _function(False), "functionItem": _function(True),
    "noOp": _plain("noOp", adds=()), "wait": _wait,
    "merge": _merge, "respondToWebhook": _respond, "emailSend": _email, "stopAndError": _stop,
    "splitOut": _split_out, "limit": _limit, "convertToFile": _to_file, "splitInBatches": _loop,
    "errorTrigger": _plain("errorTrigger", inputs=(), names=FAILED), "executeWorkflowTrigger": _plain("calledByWorkflow", inputs=()),
    "compression": _compression, "extractFromFile": _from_file,
}
