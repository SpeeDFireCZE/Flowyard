# SPDX-License-Identifier: AGPL-3.0-or-later
"""The guide of custom steps (plan 61): what a person, or an AI, needs to write a valid step's file. The reference key by
key, the JSON Schema and the prompt for an AI are all made from the format's own constants (format.py), and
tests/test_custom_step_guide.py holds the schema to the check; the examples are files of their own (examples/*.json),
checked when this module loads."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .. import nodes
from ..i18n_keys import N_
from . import format as step_format
from .runtime import SCRIPT_SECONDS, TIMEOUT_SECONDS

EXAMPLES: dict[str, dict[str, Any]] = {
    path.stem: step_format.check(json.loads(path.read_text(encoding="utf-8")))
    for path in sorted((Path(__file__).parent / "examples").glob("*.json"))}
EXAMPLE_NAMES = {"simple-api": N_("A list from an API with a token"),
                 "cloudflare": N_("Cloudflare: the zones page by page, and purge the cache"),
                 "smb-listing": N_("Files on a share: list a folder, read a file")}
SLOT = "<<what the step should do>>"


def _entry(key: str, kind: str, required: bool, says: str) -> dict[str, Any]:
    return {"key": key, "type": kind, "required": required, "says": says}


def reference() -> dict[str, Any]:
    """The file, key by key: {"top": [...], "field": [...], "operation": [...], "blocks": {use: [...]}}."""
    f = step_format
    expression = N_("an expression")
    return {
        "top": [
            _entry("format", "1", True, N_("The version of the file's format; always 1.")),
            _entry("id", "text", True, N_("Stays the same in every version: your name or team, a dot, the step's "
                                          "name, in small letters, digits and -.")),
            _entry("version", "1.2.0", True, N_("Three numbers. Raise the last for a fix, the middle for something "
                                                "new; a version once installed never changes.")),
            _entry("name", "text", True, N_("What the editor calls the step.")),
            _entry("description", "text", False, N_("One sentence on what it does, shown under its name.")),
            _entry("icon", "text", False, N_("custom, or the type of a built-in step whose icon it takes.")),
            _entry("author", "text", False, N_("Who made it.")),
            _entry("license", "text", False, N_("Under what license it may be shared.")),
            _entry("homepage", "text", False, N_("Where to read more about it.")),
            _entry("allowed", "object", False, N_("Where it may connect, by protocol: lists of host names (for "
                                                  "the protocols other than http also a name or an address of the "
                                                  "local network, such as nas or 192.168.1.10). It reaches nothing "
                                                  "else, not even through a redirect.")),
            _entry("credential", "object", False, N_("The kind of credential it signs in with; never its values. "
                                                     "Whoever uses the step chooses one of theirs.")),
            _entry("fields", "list", False, N_("The boxes the workflow's author fills in, in the step's window.")),
            _entry("operations", "list", True, N_("What the step can do; each is a list of blocks run in order.")),
            _entry("scripts", "object", False, N_("Small pieces of JavaScript, by name, that blocks call.")),
            _entry("signature", "null", False, N_("Kept for a store of steps; leave it out."))],
        "field": [
            _entry("name", "text", True, N_("Small letters, digits and _; blocks read it as params.<name>.")),
            _entry("label", "text", True, N_("What the window shows above the box.")),
            _entry("kind", ", ".join(f.FIELD_KINDS), True, N_("text, a choice from a list, a switch (yes or no), a "
                                                              "number, JSON, or pairs of a name and a value.")),
            _entry("choices", "list", False, N_("For a choice: what may be chosen.")),
            _entry("default", "", False, N_("What the box holds at first; it fits the kind.")),
            _entry("required", "true / false", False, N_("Whether the step may run with it empty.")),
            _entry("hint", "text", False, N_("A sentence under the box."))],
        "operation": [
            _entry("name", "text", True, N_("Small letters, digits and _.")),
            _entry("label", "text", True, N_("What the window's Operation offers.")),
            _entry("fields", "list", False, N_("The names of the fields this operation shows.")),
            _entry("blocks", "list", True, N_("What it does, in order."))],
        "blocks": {
            "http": [
                _entry("use", "http", True, N_("Calls an address on the web.")),
                _entry("method", ", ".join(f.METHODS), False, N_("GET when left out.")),
                _entry("url", expression, True, N_("The whole address; its host must be in allowed.http. A value in it "
                                                   "goes through the filter urlencode; a “..” in it is refused.")),
                _entry("query", N_("pairs"), False, N_("Parameters added to the address.")),
                _entry("headers", N_("pairs"), False, N_("Headers sent with it.")),
                _entry("body", "JSON", False, N_("What it sends, as JSON; a GET or HEAD sends none.")),
                _entry("sign_in", "true / false", False, N_("Sends the step's credential with it (an Akamai "
                                                            "credential signs it with EdgeGrid)."))],
            "items": [
                _entry("use", "items", True, N_("Says what goes out of the step.")),
                _entry("from", expression, True, N_("A list of objects (or one object): each is an item."))],
            "script": [
                _entry("use", "script", True, N_("Runs a script of the step.")),
                _entry("name", "text", True, N_("The script's name in scripts."))],
            "paginate": [
                _entry("use", "paginate", True, N_("Runs the block before it again for each next page.")),
                _entry("start", "JSON", False, N_("The first page: page in the expressions at first.")),
                _entry("more", N_("an expression or a script's name"), True,
                       N_("The next page from the answer; nothing (null, false, empty) when there is none.")),
                _entry("collect", expression, True, N_("What each page adds to the result: a list or one value.")),
                _entry("max", f"1–{f.MAX_PAGES}", True, N_("At most this many pages in all."))],
            **{use: [
                _entry("use", use, True, N_("Works with files on a share (SMB).") if use == "smb"
                       else N_("Works with files over FTP, FTPS or SFTP.")),
                _entry("operation", ", ".join(f.FILE_OPERATIONS), True,
                       N_("list a folder, read a file, write one, rename or delete it.")),
                _entry("path", expression, True, N_("The folder or the file.")),
                _entry("new_path", expression, False, N_("For rename: the new path.")),
                _entry("content", expression, False, N_("For write: what the file holds (text)."))]
                for use in ("smb", "ftp")},
            "ssh": [
                _entry("use", "ssh", True, N_("Runs a command over SSH.")),
                _entry("command", expression, True, N_("The command; the answer has exit_code, stdout and stderr. "
                                                       "A value from an item goes into it as it is: put each "
                                                       "through the filter shell_quote, e.g. "
                                                       "ls -- VALUE|shell_quote, never bare."))],
            "sql": [
                _entry("use", "sql", True, N_("Asks a PostgreSQL or MySQL database.")),
                _entry("query", expression, True, N_("The query, with %s for each of its "
                                                     "parameters; the answer is its rows, or how many rows a "
                                                     "statement changed.")),
                _entry("parameters", N_("a list or an expression"), False, N_("The query's parameters, in order."))],
            "email": [
                _entry("use", "email", True, N_("Sends an email over SMTP.")),
                *[_entry(key, expression, key == "to", N_("Addresses separated by commas.") if key in
                         ("to", "cc", "bcc") else N_("Its text.")) for key in ("to", "cc", "bcc", "subject", "text",
                                                                              "html")]]},
    }


def _when(name: str, value: str, then: dict[str, Any]) -> dict[str, Any]:
    return {"if": {"properties": {name: {"const": value}}}, "then": then}


def _block_schema(use: str) -> dict[str, Any]:
    f = step_format
    needed = {"type": "string", "maxLength": f.MAX_BODY, "pattern": "\\S"}
    text = {"type": "string", "maxLength": f.MAX_BODY}
    line = {"type": "string", "maxLength": f.MAX_URL}
    needed_line = {**line, "pattern": "\\S"}
    shapes: dict[str, dict[str, Any]] = {
        "method": {"enum": list(f.METHODS)}, "url": needed_line, "query": {"type": "array"}, "headers": {"type": "array"},
        "body": {}, "sign_in": {"type": "boolean"}, "from": needed_line, "name": {"type": "string"},
        "operation": {"enum": list(f.FILE_OPERATIONS)}, "path": needed_line, "new_path": line, "content": text,
        "command": needed, "parameters": {"type": ["array", "string"]}, "to": needed_line, "cc": line, "bcc": line,
        "subject": line, "text": text, "html": text, "start": {"maxLength": f.MAX_TEXT}, "more": needed_line,
        "collect": needed_line, "max": {"type": "integer", "minimum": 1, "maximum": f.MAX_PAGES}}
    required = {"http": ["url"], "items": ["from"], "script": ["name"], "smb": ["operation", "path"],
                "ftp": ["operation", "path"], "ssh": ["command"], "sql": ["query"], "email": ["to"],
                "paginate": ["more", "collect", "max"]}[use]
    properties = {"use": {"const": use}}
    for key in sorted(f.BLOCK_KEYS[use] - {"use"}):
        properties[key] = needed if use == "sql" and key == "query" else shapes[key]
    found = {"type": "object", "properties": properties, "required": ["use", *required], "additionalProperties": False}
    if use in ("smb", "ftp"):
        found["allOf"] = [_when("operation", "rename", {"required": ["new_path"], "properties": {"new_path": needed_line}}),
                          _when("operation", "write", {"required": ["content"]})]
    return found


def _signing_in(block: dict[str, Any], kinds: tuple[str, ...]) -> dict[str, Any]:
    """A file with such a block names a credential of one of the kinds."""
    has = {"contains": {"properties": {"blocks": {"contains": {"properties": block, "required": list(block)}}},
                        "required": ["blocks"]}}
    return {"if": {"properties": {"operations": has}}, "then": {"required": ["credential"], "properties": {
        "credential": {"type": "object", "properties": {"kind": {"enum": list(kinds)}}}}}}


def schema() -> dict[str, Any]:
    """The JSON Schema (2020-12) of a step's file."""
    f = step_format
    label = {"type": "string", "minLength": 1, "maxLength": f.MAX_NAME, "pattern": "^[^{}]*[^{}\\s][^{}]*$"}
    name = {"type": "string", "pattern": f"^{f.NAME.pattern}$"}
    host = {"type": "string", "maxLength": 253, "pattern": f"^{f.HOST.pattern}$"}
    # a protocol other than http may also name a host of the local network: one name, or an address
    local = {"type": "string", "maxLength": 253, "pattern": f"^(?:{f.HOST.pattern}|{f.LOCAL_HOST.pattern})$"}
    text = {"type": "string", "maxLength": f.MAX_TEXT, "pattern": "^[^{}]*$"}
    plain = {"type": ["string", "null"], "maxLength": f.MAX_TEXT, "not": {"type": "string", "pattern": "\\{\\{|\\{%"}}
    pair = {"type": "object", "properties": {"name": {}, "value": {}}, "additionalProperties": False}
    defaults = {"text": plain, "choice": plain, "switch": {"type": ["boolean", "null"]},
                "number": {"type": ["number", "null"]}, "pairs": {"type": ["array", "null"], "items": pair}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://flowyard.invalid/custom-step.schema.json",
        "title": "A custom step of Flowyard",
        "type": "object",
        "required": ["format", "id", "version", "name", "operations"],
        "additionalProperties": False,
        "properties": {
            "format": {"const": f.FORMAT},
            "id": {"type": "string", "maxLength": f.MAX_ID, "pattern": f"^{f.ID.pattern}$"},
            "version": {"type": "string", "pattern": f"^{f.VERSION.pattern}$"},
            "name": label, "description": text, "author": text, "license": text, "homepage": text,
            "icon": {"enum": ["custom", *sorted(nodes.BUILT_IN)]},
            "allowed": {"type": "object", "additionalProperties": False,
                        "properties": {protocol: {"type": "array", "maxItems": f.MAX_HOSTS,
                                                  "items": host if protocol == "http" else {"$ref": "#/$defs/host"}}
                                       for protocol in f.PROTOCOLS}},
            "credential": {"oneOf": [{"type": "null"}, {
                "type": "object", "required": ["kind"], "additionalProperties": False,
                "properties": {"kind": {"enum": list(f.CREDENTIAL_KINDS)}}}]},
            "fields": {"type": "array", "maxItems": f.MAX_FIELDS, "items": {
                "type": "object", "required": ["name", "label", "kind"], "additionalProperties": False,
                "properties": {"name": {**name, "not": {"enum": sorted(f.RESERVED_FIELDS)}}, "label": label,
                               "kind": {"enum": list(f.FIELD_KINDS)},
                               "choices": {"type": "array", "minItems": 1, "items": label}, "default": {},
                               "required": {"type": "boolean"}, "hint": text},
                "allOf": [_when("kind", "choice", {"required": ["choices"]}),
                          *(_when("kind", kind, {"properties": {"default": shape}}) for kind, shape in defaults.items())]}},
            "operations": {"type": "array", "minItems": 1, "maxItems": f.MAX_OPERATIONS, "items": {
                "type": "object", "required": ["name", "label", "blocks"], "additionalProperties": False,
                "properties": {"name": name, "label": label, "fields": {"type": "array", "items": {"type": "string"}},
                               "blocks": {"type": "array", "minItems": 1, "maxItems": f.MAX_BLOCKS,
                                          "items": {"$ref": "#/$defs/block"}}}}},
            "scripts": {"type": "object", "maxProperties": f.MAX_SCRIPTS, "propertyNames": name,
                        "additionalProperties": {"type": "string", "maxLength": f.MAX_SCRIPT}},
            "signature": {"type": "null"}},
        "allOf": [_signing_in({"use": {"const": "http"}, "sign_in": {"const": True}}, f.HTTP_KINDS),
                  *(_signing_in({"use": {"const": use}}, kinds) for use, kinds in f.BLOCK_KINDS.items())],
        "$defs": {"block": {"oneOf": [_block_schema(use) for use in f.BLOCK_KEYS]}, "host": local},
    }


def ai_prompt() -> str:
    """The prompt a person gives an AI to write a step's file (English: what models read best; the AI answers the
    person in their own language)."""
    f = step_format
    kinds = {use: " or ".join(f.BLOCK_KINDS[use]) for use in f.BLOCK_KINDS}
    example = json.dumps(EXAMPLES["cloudflare"], indent=1, ensure_ascii=False)
    return f"""You write a custom step for Flowyard, a self-hosted workflow automation. A custom step is one JSON file \
that Flowyard checks and installs; it then appears in the editor like any built-in step.

What the step should do: {SLOT}

Rules (Flowyard refuses a file that breaks one):
- Answer with the file only: one JSON object that fits the JSON Schema below. No comments in it.
- "format" is {f.FORMAT}; "id" is author.name in small letters, digits, - and dots; "version" like 1.0.0.
- The step never holds a secret: "credential" says only its kind ({", ".join(f.CREDENTIAL_KINDS)}); whoever uses \
the step chooses their own credential of that kind in Flowyard.
- "allowed" lists, by protocol ({", ".join(f.PROTOCOLS)}), the host names the step may reach (api.example.com or \
*.example.com; no port or scheme; for protocols other than http also a local name or address such as nas or \
192.168.1.10). It reaches nothing else, not even through a redirect.
- "fields" are the boxes the workflow's author fills in; blocks read them as {{{{ params.<name> }}}}.
- An operation is a list of blocks run in order for each item. Each block's answer is {{{{ answer }}}} in the next one.
  - http: method, url, query and headers (lists of {{"name", "value"}}), body; "sign_in": true sends the credential \
(an http kind: {", ".join(f.HTTP_KINDS)}; akamai signs with EdgeGrid). It has {TIMEOUT_SECONDS} seconds. Its answer is \
{{status, headers, body}}; a file as the body is {{name, size, text}} (or base64 for binary). A value in the url goes \
through the filter urlencode ("/zones/{{{{ params.zone | urlencode }}}}"); an address with ".." in it is refused.
  - items: "from" is an expression giving a list of objects; each goes out as an item. Without it the last answer \
goes out as one item.
  - script: runs a piece of JavaScript from "scripts" by name; it gets answer, params, json and page and returns a \
value within {SCRIPT_SECONDS:g} seconds. Scripts have no network, files, modules or timers, and never see a credential.
  - paginate: right after an http, smb, ftp, ssh or sql block: runs it again while "more" (an expression, or a \
script's name) gives the next page, at most "max" (1 to {f.MAX_PAGES}) pages; {{{{ page }}}} is "start" at first, \
then what "more" gave; the answer is what "collect" took from each page, one list.
  - smb and ftp: "operation" one of {", ".join(f.FILE_OPERATIONS)}, "path", "new_path" for rename, "content" for \
write. read answers {{name, size, text}} (or base64 for binary).
  - ssh: "command"; its answer is {{exit_code, stdout, stderr}}. Values from items go into the command as they \
are: put every one through the filter shell_quote ("ls -- {{{{ json.path | shell_quote }}}}"), never bare (shell \
injection).
  - sql: "query" with %s for each parameter (PostgreSQL and MySQL alike; %% for a percent sign), "parameters" a \
list; never a value pasted into the query. Its answer is the rows, or [{{"sql": {{"rows_changed": 3}}}}].
  - email: "to", "cc", "bcc", "subject", "text", "html"; its answer is {{"email": {{"to", "cc", "message_id", \
"refused"}}}}.
  - The credential kinds a protocol block takes: {"; ".join(f"{use}: {kind}" for use, kind in kinds.items())}.
- Expressions are {{{{ … }}}} (Jinja-like): they see params, json (the item), answer, page, index and now; never other \
steps or variables. Names and labels hold no {{ or }}.
- Limits: {f.MAX_FIELDS} fields, {f.MAX_OPERATIONS} operations, {f.MAX_BLOCKS} blocks an operation, {f.MAX_SCRIPTS} \
scripts of {f.MAX_SCRIPT} characters, {f.MAX_HOSTS} hosts a protocol, names of {f.MAX_NAME} characters.

If something the step should do is not possible with these blocks, say so instead of guessing.

The JSON Schema of the file:
{json.dumps(schema(), indent=1)}

An example (a step for Cloudflare):
{example}
"""
