# SPDX-License-Identifier: AGPL-3.0-or-later
"""A custom step's file and its check (plan 59, Task 1). What a stranger's file may hold, and nothing else: its
fields, its operations of blocks, its pieces of JavaScript, the hosts it may reach; never a secret (a key nobody
names is refused, so a token cannot hide in one). `check` gives the step as it is kept, or Invalid by part."""
from __future__ import annotations

import math
import re
from typing import Any

from .. import nodes
from ..credentials.kinds import service_host
from ..i18n_keys import N_
from ..nodes.values import as_dict, as_list
from ..projects import FieldProblem, Invalid

FORMAT = 1
TOP_KEYS = {"format", "id", "version", "name", "description", "icon", "author", "license", "homepage", "allowed",
            "credential", "fields", "operations", "scripts", "signature"}
ID = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
HOST = re.compile(r"(\*\.)?([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{0,61}[A-Za-z0-9]")
# A host a protocol other than http may name besides (review of plan 61, M7), as its credential may (kinds.service_host):
# a server of the local network by its name, such as NAS or db_1, or by its address (IPv4, IPv6)
LOCAL_HOST = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9_.-]{0,251}[A-Za-z0-9_])?|[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*")
# Where a step may connect, by protocol (plan 61): an http block to `http`, a protocol block to its own.
PROTOCOLS = ("http", "smb", "ftp", "ssh", "sql", "smtp")
HTTP_KINDS = ("header", "bearer", "basic", "query", "oauth2", "akamai")  # an http block signs in with one (EdgeGrid too)
CREDENTIAL_KINDS = (*HTTP_KINDS, "smb", "ftp", "ssh", "postgres", "mysql", "smtp")
# A protocol block: the protocol of its hosts, and the kinds of credential it connects with (Flowyard's own steps').
BLOCK_PROTOCOL = {"smb": "smb", "ftp": "ftp", "ssh": "ssh", "sql": "sql", "email": "smtp"}
BLOCK_KINDS = {"smb": ("smb",), "ftp": ("ftp", "ssh"), "ssh": ("ssh",), "sql": ("postgres", "mysql"),
               "email": ("smtp",)}
FILE_OPERATIONS = ("list", "read", "write", "rename", "delete")
MAX_PAGES = 100
FIELD_KINDS = ("text", "choice", "switch", "number", "json", "pairs")
FIELD_KEYS = {"name", "label", "kind", "default", "required", "choices", "hint"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
BLOCK_KEYS = {"http": {"use", "method", "url", "query", "headers", "body", "sign_in"},
              "script": {"use", "name"}, "items": {"use", "from"},
              "smb": {"use", "operation", "path", "new_path", "content"},
              "ftp": {"use", "operation", "path", "new_path", "content"},
              "ssh": {"use", "command"}, "sql": {"use", "query", "parameters"},
              "email": {"use", "to", "cc", "bcc", "subject", "text", "html"},
              "paginate": {"use", "start", "more", "collect", "max"}}
REPEATED = ("http", "smb", "ftp", "ssh", "sql")  # the blocks paginate may repeat
MAX_ID, MAX_NAME, MAX_TEXT, MAX_URL = 80, 60, 500, 2000
MAX_HOSTS, MAX_FIELDS, MAX_OPERATIONS, MAX_BLOCKS, MAX_SCRIPTS, MAX_SCRIPT = 20, 30, 20, 10, 10, 20_000
MAX_BODY = 100_000
RESERVED_FIELDS = {"operation"}

NOT_A_STEP = N_("This is no custom step of Flowyard.")


class _Problems:
    def __init__(self) -> None:
        self.found: list[FieldProblem] = []

    def add(self, part: str, message: str, **values: Any) -> None:
        """A sentence of its own for each problem, translated (plan 61: the maker says them to a person who has never
        seen a step's file)."""
        self.found.append(FieldProblem(part, message, values))


def _text(value: Any, longest: int, *, empty: bool = False) -> bool:
    return isinstance(value, str) and (empty or value.strip() != "") and len(value) <= longest


def _label(value: Any, longest: int, *, empty: bool = False) -> bool:
    """A text the editor shows (a name, a label, a hint): without braces, as it goes through the translation, whose
    {placeholders} a brace would start (review of plans 55-59)."""
    return _text(value, longest, empty=empty) and "{" not in value and "}" not in value


def _plain(value: Any) -> bool:
    """No expression anywhere in a default (security review of 7. 12., M1: a default is evaluated where the step runs,
    with the other steps' data and the project's variables, even for a field its operation hides) and no number that
    is not finite (L4: refused by PostgreSQL's JSON)."""
    if isinstance(value, str):
        return "{{" not in value and "{%" not in value
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(_plain(key) and _plain(one) for key, one in value.items())
    if isinstance(value, list):
        return all(_plain(one) for one in value)
    return True


def _default_fits(field: dict[str, Any]) -> bool:
    """A field's default as its kind reads it (review of plans 55-59, I3: a hint or default of another shape broke the
    editor's list of steps for everybody), a plain value (_plain)."""
    if "default" not in field or field["default"] is None:
        return True
    value, kind = field["default"], field["kind"]
    if not _plain(value):
        return False
    if kind == "text":
        return isinstance(value, str) and len(value) <= MAX_TEXT
    if kind == "choice":
        return value in field.get("choices", [])
    if kind == "switch":
        return isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "pairs":
        return isinstance(value, list) and all(isinstance(one, dict) and set(one) <= {"name", "value"} for one in value)
    return len(str(value)) <= MAX_BODY  # json


def _check_head(data: dict[str, Any], problems: _Problems) -> None:
    if data.get("format") != FORMAT:
        problems.add("format", N_("The format is {format}."), format=FORMAT)
    if not isinstance(data.get("id"), str) or len(data["id"]) > MAX_ID or not ID.fullmatch(data["id"]):
        problems.add("id", N_("An id is like author.name: small letters, digits, - and dots, at most {most} characters."),
                     most=MAX_ID)
    if not isinstance(data.get("version"), str) or not VERSION.fullmatch(data["version"]):
        problems.add("version", N_("A version is three numbers, such as 1.2.0."))
    if not _label(data.get("name"), MAX_NAME):
        problems.add("name", N_("A name of 1 to {most} characters, without curly brackets."), most=MAX_NAME)
    for key in ("description", "author", "license", "homepage"):
        if key in data and not _label(data[key], MAX_TEXT, empty=True):
            problems.add(key, N_("{key}: a text of at most {most} characters, without curly brackets."), key=key,
                         most=MAX_TEXT)
    if data.get("signature") is not None:  # whatever it held, a token too, Export gave on
        problems.add("signature", N_("The signature is kept for a store of steps: leave it out."))
    icon = data.get("icon", "custom")
    if icon != "custom" and (not isinstance(icon, str) or icon not in nodes.BUILT_IN):
        problems.add("icon", N_("The icon is a built-in step's type, or custom."))


def _check_allowed(data: dict[str, Any], problems: _Problems) -> None:
    allowed = data.get("allowed", {})
    if not isinstance(allowed, dict) or set(allowed) - set(PROTOCOLS):
        problems.add("allowed", N_("The hosts go by protocol: {protocols}."), protocols=", ".join(PROTOCOLS))
        return
    for protocol, hosts in allowed.items():
        local = protocol != "http"  # a NAS, a database, a server of the local network
        if not isinstance(hosts, list) or len(hosts) > MAX_HOSTS or not all(
                isinstance(host, str) and len(host) <= 253
                and (HOST.fullmatch(host) or (local and LOCAL_HOST.fullmatch(host) and service_host(host))) for host in hosts):
            problems.add("allowed", N_("{protocol}: at most {most} host names such as api.example.com or *.example.com; no "
                                       "address, port or https://.") if not local else
                         N_("{protocol}: at most {most} hosts such as files.example.com, *.example.com, nas or 192.168.1.10; "
                            "no port or path."), protocol=str(protocol)[:40], most=MAX_HOSTS)


def _check_fields(data: dict[str, Any], problems: _Problems) -> set[str]:
    fields = data.get("fields", [])
    if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
        problems.add("fields", N_("At most {most} fields."), most=MAX_FIELDS)
        return set()
    names: set[str] = set()
    for field in fields:
        if not isinstance(field, dict) or set(field) - FIELD_KEYS or not isinstance(field.get("name"), str) \
                or not NAME.fullmatch(field["name"]) or field["name"] in RESERVED_FIELDS | names \
                or field.get("kind") not in FIELD_KINDS or not _label(field.get("label"), MAX_NAME):
            problems.add("fields", N_("A field has a name (small letters, digits and _, one of its own), a label and a "
                                      "kind ({kinds})."), kinds=", ".join(FIELD_KINDS))
            continue
        if field["kind"] == "choice" and not (isinstance(field.get("choices"), list) and field["choices"] and all(
                _label(choice, MAX_NAME) for choice in field["choices"])):
            problems.add("fields", N_("The choice {name} needs its choices."), name=field["name"])
        elif not _plain(field.get("default")):
            problems.add("fields", N_("{name}: a default is a plain value, without an expression: it is not worked "
                                      "out where the step runs."), name=field["name"])
        elif field["kind"] == "json" and isinstance(field.get("default"), str) and field["default"].lstrip()[:1] in ("{", "["):
            problems.add("fields", N_("{name}: the default is the object or the list itself, not a text of it."),
                         name=field["name"])
        elif not _default_fits(field) or ("hint" in field and not _label(field["hint"], MAX_TEXT, empty=True)) \
                or not isinstance(field.get("required", False), bool):
            problems.add("fields", N_("{name}: a hint is a text, required is true or false, and the default fits the "
                                      "kind."), name=field["name"])
        names.add(field["name"])
    return names


def _optional(block: dict[str, Any], key: str, longest: int) -> bool:
    return key not in block or _text(block[key], longest, empty=True)


def _check_protocol_block(use: str, block: dict[str, Any], problems: _Problems) -> None:
    """A protocol block's own keys (plan 61): expressions of at most their limits."""
    if use in ("smb", "ftp"):
        operation = block.get("operation")
        right = operation in FILE_OPERATIONS and _text(block.get("path"), MAX_URL) \
            and _optional(block, "new_path", MAX_URL) and _optional(block, "content", MAX_BODY) \
            and (operation != "rename" or _text(block.get("new_path"), MAX_URL)) \
            and (operation != "write" or "content" in block)
        if not right:
            problems.add("operations", N_("A {use} block has an operation ({operations}) and a path; rename also a new "
                                          "path, write its content."), use=use, operations=", ".join(FILE_OPERATIONS))
    elif use == "ssh" and not _text(block.get("command"), MAX_BODY):
        problems.add("operations", N_("An ssh block has a command."))
    elif use == "sql" and not (_text(block.get("query"), MAX_BODY) and (
            "parameters" not in block or isinstance(block["parameters"], list)
            and len(str(block["parameters"])) <= MAX_BODY or _text(block["parameters"], MAX_BODY))):
        problems.add("operations", N_("A sql block has a query, and its parameters as a list or an expression."))
    elif use == "email" and not (_text(block.get("to"), MAX_URL) and all(
            _optional(block, key, MAX_URL) for key in ("cc", "bcc", "subject"))
            and all(_optional(block, key, MAX_BODY) for key in ("text", "html"))):
        problems.add("operations", N_("An email block says who it goes to; the rest are texts."))


def _check_paginate(block: dict[str, Any], before: Any, scripts: set[str], problems: _Problems) -> None:
    more = block.get("more")
    right = (isinstance(before, dict) and before.get("use") in REPEATED
             and isinstance(block.get("max"), int) and not isinstance(block.get("max"), bool)
             and 1 <= block["max"] <= MAX_PAGES and _text(block.get("collect"), MAX_URL)
             and isinstance(more, str) and (more in scripts or ("{{" in more and _text(more, MAX_URL)))
             and len(str(block.get("start", ""))) <= MAX_TEXT)
    if not right:
        problems.add("operations", N_("Paginate follows a block of {blocks}, and has more (an expression or a "
                                         "script), collect (an expression) and max (1 to {most})."),
                     blocks=", ".join(REPEATED), most=MAX_PAGES)


def _check_block(block: Any, scripts: set[str], problems: _Problems, before: Any) -> None:
    use = as_dict(block).get("use")
    if not isinstance(use, str) or use not in BLOCK_KEYS or set(block) - BLOCK_KEYS[use]:  # a list or object: none
        problems.add("operations", N_("A block is one of {uses}, with its own keys only."), uses=", ".join(BLOCK_KEYS))
        return
    if use in BLOCK_PROTOCOL:
        _check_protocol_block(use, block, problems)
        return
    if use == "paginate":
        _check_paginate(block, before, scripts, problems)
        return
    if use == "http":
        method = block.get("method", "GET")  # a text first: a list or an object never reaches `in` (review of 7. 12.)
        if not isinstance(method, str) or method not in METHODS or not _text(block.get("url"), MAX_URL) \
                or not isinstance(block.get("sign_in", False), bool) \
                or any(not isinstance(block.get(key, []), list) for key in ("query", "headers")) \
                or len(str(block.get("body", ""))) > MAX_BODY:
            problems.add("operations", N_("An http block has a method, an address, query and headers as pairs, and a "
                                              "body."))
    elif use == "script" and (not isinstance(block.get("name"), str) or block.get("name") not in scripts):
        problems.add("operations", N_("There is no script {name}."), name=str(block.get("name"))[:80])
    elif use == "items" and not _text(block.get("from"), MAX_URL):
        problems.add("operations", N_("An items block says where the items come from, as an expression."))


def _check_operations(data: dict[str, Any], fields: set[str], scripts: set[str], problems: _Problems) -> None:
    operations = data.get("operations")
    if not isinstance(operations, list) or not 1 <= len(operations) <= MAX_OPERATIONS:
        problems.add("operations", N_("From 1 to {most} operations."), most=MAX_OPERATIONS)
        return
    names: set[str] = set()
    for operation in operations:
        if not isinstance(operation, dict) or set(operation) - {"name", "label", "fields", "blocks"} \
                or not isinstance(operation.get("name"), str) or not NAME.fullmatch(operation["name"]) \
                or operation["name"] in names or not _label(operation.get("label"), MAX_NAME):
            problems.add("operations", N_("An operation has a name (small letters, digits and _, one of its own) and "
                                          "a label."))
            continue
        names.add(operation["name"])
        shown = operation.get("fields", [])
        if not isinstance(shown, list) or not all(isinstance(one, str) for one in shown) or set(shown) - fields:
            problems.add("operations", N_("{name}: it shows only fields of the step."), name=operation["name"])
        blocks = operation.get("blocks")
        if not isinstance(blocks, list) or not 1 <= len(blocks) <= MAX_BLOCKS:
            problems.add("operations", N_("{name}: from 1 to {most} blocks."), name=operation["name"], most=MAX_BLOCKS)
            continue
        for at, block in enumerate(blocks):
            _check_block(block, scripts, problems, blocks[at - 1] if at else None)


def _check_scripts(data: dict[str, Any], problems: _Problems) -> set[str]:
    scripts = data.get("scripts", {})
    if not isinstance(scripts, dict) or len(scripts) > MAX_SCRIPTS or not all(
            isinstance(name, str) and NAME.fullmatch(name) and isinstance(code, str) and len(code) <= MAX_SCRIPT
            for name, code in scripts.items()):
        problems.add("scripts", N_("At most {most} scripts of {length} characters, each with a name."),
                     most=MAX_SCRIPTS, length=MAX_SCRIPT)
        return set()
    return set(scripts)


def _check_credential_fits(data: dict[str, Any], problems: _Problems) -> None:
    """Every block that connects finds the step's credential of a kind it takes (plan 61): an http block that signs in
    an http kind, a protocol block its protocol's. In a draft each of them may be anything."""
    kind = as_dict(data.get("credential")).get("kind")
    blocks = [as_dict(block) for operation in as_list(data.get("operations"))
              for block in as_list(as_dict(operation).get("blocks"))]
    uses = {block["use"] for block in blocks if isinstance(block.get("use"), str)}
    for use in sorted(uses & set(BLOCK_KINDS)):
        if kind not in BLOCK_KINDS[use]:
            problems.add("credential", N_("The {use} blocks connect with a credential of {kinds}."), use=use,
                         kinds=", ".join(BLOCK_KINDS[use]))
    if any(block.get("use") == "http" and block.get("sign_in") is True for block in blocks) and kind not in HTTP_KINDS:
        problems.add("credential", N_("An http block signs in with {kinds}."), kinds=", ".join(HTTP_KINDS))


def _check_credential(data: dict[str, Any], problems: _Problems) -> None:
    credential = data.get("credential")
    if credential is not None and (not isinstance(credential, dict) or set(credential) != {"kind"}
                                   or credential["kind"] not in CREDENTIAL_KINDS):
        problems.add("credential", N_("A credential is none, or a kind of {kinds}; never its values."),
                     kinds=", ".join(CREDENTIAL_KINDS))


def check(data: Any) -> dict[str, Any]:
    """The step as it is kept, or Invalid naming every part that is not right."""
    if not isinstance(data, dict):
        raise Invalid([FieldProblem("file", NOT_A_STEP)])
    problems = _Problems()
    if set(data) - TOP_KEYS:
        problems.add("file", N_("Unknown parts: {parts}."), parts=", ".join(sorted(map(str, set(data) - TOP_KEYS)))[:200])
    _check_head(data, problems)
    _check_allowed(data, problems)
    _check_credential(data, problems)
    scripts = _check_scripts(data, problems)
    _check_operations(data, _check_fields(data, problems), scripts, problems)
    _check_credential_fits(data, problems)
    if problems.found:
        raise Invalid(problems.found)
    return data
