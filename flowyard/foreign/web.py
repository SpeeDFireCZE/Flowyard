# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the web starts, from n8n: a webhook, and a form with the page that ends one as Flowyard's Form start and Form
ending (the owner, 27. 12. 2026: a form became a step that does nothing, and the workflow had no start). A field is named
here by small letters, digits and _, there by anything: `Made.names` says which became which, for what reads the answers
(flowyard/foreign/after.py). The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..form_fields import RESERVED_NAMES
from ..i18n_keys import N_
from ..nodes.forms import MAX_FIELDS, MAX_HINT, MAX_LABEL, MAX_OPTIONS
from ..nodes.values import as_dict
from .calls import METHODS, method_of
from .made import Made, Mapper, Said, on_one_line, rows_of

NAMED_HERE = N_("From n8n: fields of the form have other names here: {names}.")
KINDS = {"text": "text", "textarea": "long_text", "number": "number", "email": "email", "date": "date",
         "dropdown": "choice", "radio": "choice", "checkbox": "choice", "file": "file", "password": "text"}
ROW_KEYS = ("fieldLabel", "fieldName", "fieldType", "requiredField", "placeholder", "fieldOptions", "multiselect",
            "multipleFiles")
# who may call or fill in; any other way becomes one that is closed until it is set up here, never one open to anybody
HOOK_AUTH = {"none": "none", "basicAuth": "basic"}
FORM_AUTH = {"none": "none", "basicAuth": "password"}


def _path(given: Any, said: Said) -> str:
    """A path as one may be here; said when it is another one, as one with a part that changes (/user/:id)."""
    asked = str(given or "").strip().strip("/")
    made = "".join(char if char.isascii() and (char.isalnum() or char in "-_.~/") else "-" for char in asked)[:200]
    if made != asked:
        said.dropped.append(f"path: {asked[:300]}")
    return made


def _auth(p: dict[str, Any], known: dict[str, str], closed: str, said: Said) -> str:
    """`closed`: what is asked where the way there has none here, or only some addresses were let in."""
    asked = p.get("authentication") or "none"
    if asked not in known:
        said.dropped.append("authentication")
    limited = as_dict(p.get("options")).get("ipWhitelist")
    return closed if limited and asked == "none" else known.get(asked, closed)


def _webhook(p: dict[str, Any], _v: float, said: Said) -> Made:
    methods = p.get("httpMethod", "GET")
    methods = methods if isinstance(methods, list) and methods else [methods]
    respond = {"lastNode": "after_last", "responseNode": "respond_step"}.get(p.get("responseMode"), "immediately")
    said.rest(as_dict(p.get("options")), (), "options.")
    return Made("webhookTrigger", {"path": _path(p.get("path"), said), "respond": respond,
                                   "auth": _auth(p, HOOK_AUTH, "token", said),
                                   "method": method_of(methods[0], METHODS, said, methods[1:])}, inputs=(),
                names={"webhookUrl": "url", "params": None, "executionMode": None})


def _plain(text: Any, joiner: str) -> str:
    """The text in small English letters and digits, `joiner` for all else: "Order No. 5" is order_no_5."""
    letters = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", joiner, letters).strip(joiner)


def _own_name(theirs: str, taken: set[str]) -> str:
    base = _plain(theirs, "_") or "field"
    base = (f"field_{base}" if base[0].isdigit() else base)[:60]
    name, number = base, 1
    while name in taken or name in RESERVED_NAMES:
        number += 1
        name = f"{base}_{number}"
    taken.add(name)
    return name


def _seen(text: Any, longest: int) -> str:
    return on_one_line(text)[:longest].strip()


def _field(row: dict[str, Any], kind: str, name: str, said: Said) -> dict[str, Any]:
    found = [_seen(one.get("option"), MAX_LABEL) for one in rows_of(row, "fieldOptions", "values")]
    options = list(dict.fromkeys(filter(None, found)))
    if len(options) > MAX_OPTIONS:
        said.dropped.append(f"fieldOptions: {', '.join(options[MAX_OPTIONS:MAX_OPTIONS + 5])}…")
        del options[MAX_OPTIONS:]
    ours, hint = KINDS[kind], row.get("placeholder")
    if kind == "checkbox" and len(options) == 1:  # one box to tick is yes or no
        ours, hint, options = "checkbox", options[0], []
    elif kind in ("checkbox", "password"):  # several at once, a text nobody sees
        said.dropped.append(kind)
    if row.get("multiselect"):
        said.dropped.append("multiselect")
    said.rest(row, ROW_KEYS)
    return {"kind": ours, "label": _seen(row.get("fieldLabel") or row.get("fieldName"), MAX_LABEL), "name": name,
            "required": row.get("requiredField") is True, "hint": _seen(hint, MAX_HINT),
            "options": options if ours == "choice" else []}


def _fields(rows: list[dict[str, Any]], made: Made, said: Said) -> list[dict[str, Any]]:
    fields, taken = [], set()
    for row in filter(None, rows):
        kind = str(row.get("fieldType") or "text")
        theirs = str(row.get("fieldName") or row.get("fieldLabel") or "")
        if kind not in KINDS:  # a hidden one, a piece of HTML
            said.dropped.append(kind)
            made.names.setdefault(theirs, None)
            continue
        name = _own_name(theirs, taken)
        fields.append(_field(row, kind, name, said))
        made.names.setdefault(theirs, name)
        if kind == "file" and row.get("multipleFiles") is not False:  # one here
            said.dropped.append(f"multipleFiles: {theirs}")
        if kind == "file":  # there a file has the name's letters alone, and a number when there may be more
            file = re.sub(r"\W", "_", theirs, flags=re.ASCII)
            made.files |= {file: name, f"{file}_0": name}
    return fields


def _start(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    rows, options = rows_of(p, "formFields", "values"), as_dict(p.get("options"))
    if len(rows) > MAX_FIELDS:
        return None
    title = said.text(p.get("formTitle", ""), "title")
    path = _path(p.get("path") or options.get("path"), said) or _plain(title, "-")[:200]
    made = Made("formTrigger", {
        "path": "/".join("sent-form" if part.lower() == "sent" else part for part in path.split("/")), "title": title,  # taken here
        "description": said.text(p.get("formDescription", ""), "description"),
        "auth": _auth(p, FORM_AUTH, "users", said)}, inputs=())
    if options.get("buttonLabel"):
        made.params["send_label"] = said.text(options["buttonLabel"], "send_label")
    made.params["fields"] = _fields(rows, made, said)
    renamed = [f"{theirs} → {name}" for theirs, name in made.names.items() if name and theirs != name]
    if renamed:
        said.say(NAMED_HERE, names=", ".join(renamed))
    made.names = {"submittedAt": "=execution.started_at", "formMode": None, **made.names}
    if p.get("responseMode") == "responseNode":  # the page waits for the end of the run here too: only this one differs
        said.dropped.append("responseMode")
    said.rest(options, ("path", "buttonLabel", "appendAttribution"), "options.")
    return made


def _page(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    """The page that ends a form; one more page of fields between two steps has no counterpart."""
    answer = p.get("respondWith", "text")
    if p.get("operation") != "completion" or answer not in ("text", "redirect"):
        return None
    if answer == "redirect":
        made = Made("formEnding", {"mode": "redirect", "url": said.text(p.get("redirectUrl", ""), "url")})
    else:
        made = Made("formEnding", {"mode": "page", "title": said.text(p.get("completionTitle", ""), "title"),
                                   "text": said.text(p.get("completionMessage", ""), "text")})
    said.rest(as_dict(p.get("options")), ("formTitle",), "options.")
    return made


MAPPERS: dict[str, Mapper] = {"webhook": _webhook, "formTrigger": _start, "form": _page}
