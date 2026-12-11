# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow's file, to move it between instances (plan 58; spec 2026-12-06 workflow export; the owner, 6. 12.:
without credentials and other internal data such as URLs, "really only the build of the steps").

Never in a file: the steps' credentials, pinned data, a start step's failure action (it names a workflow of this
instance), anything outside the definition (runs, versions, members, tags, the project, webhook tokens).

- Only the structure (the default): the steps (id, type, name, position, package, their settings On error and
  Retry), the connections, the packages; every field empty (its default).
- With the steps' settings: the fields kept, except what names this instance, its people, its places or a secret: a
  field that names another workflow or people, a webhook's or a form's path, a folder to move mail to, a field or a
  pair (header, query) named as a secret (key, token, password, …); a text under a key named as an address (host,
  server, path, to, …) is emptied, any other text loses its URLs, e-mail and IP addresses and host names (its words
  stay: Code's code). An expression {{ … }} is no address: what it names is data. Only the definition's known parts
  go; its sticky notes (plan 62) with their text cleaned as a field's, emptied when only the structure goes."""
from __future__ import annotations

import copy
import re
from typing import Any

from . import definitions, foreign, nodes, step_versions
from .i18n_keys import N_
from .projects import FieldProblem, Invalid

FORMAT = 1
KIND = "flowyard-workflow"
MAX_NAME = 200
MAX_BYTES = 2 * 1024 * 1024  # a file, as a request's body at most (web/body_limit.py)
TOO_BIG = N_("The file is too big: 2 MB at most.")
NOT_A_FILE = N_("This is no workflow file of Flowyard.")
UNKNOWN_STEPS = N_("This Flowyard does not know these steps: {types}")

KEPT_KEYS = ("id", "name", "type", "type_version", "position", "params", "credentials", "settings", "package")
NAMING_KINDS = ("workflow", "people")  # a field that names another workflow, or people of this instance
NAMED_PLACES = {("webhookTrigger", "path"), ("formTrigger", "path"), ("emailTrigger", "move_to"),
                ("jiraTrigger", "path")}  # plan 70
# only the known parts (review, M7; notes: plan 62)
DEFINITION_KEYS = ("engine_version", "nodes", "edges", "settings", "packages", "notes")
# A name that holds a secret: a field's, a header's, a query parameter's (review of plans 55-59, I2)
SECRET_NAME = re.compile(r"auth|token|key|secret|pass|cookie|signature|session|credential", re.IGNORECASE)
# A host name without a scheme (db01.corp.local, api.example.com): by its top-level name, so a property chain in
# code (item.json.name) is no host
BARE_HOST = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:com|net|org|io|cz|sk|de|eu|at|ch|pl|uk|us|"
                       r"local|lan|internal|corp|home|intranet|dev|app|cloud)\b", re.IGNORECASE)
ADDRESS_KEYS = {"host", "hostname", "server", "domain", "address", "url", "endpoint", "path", "new_path", "channel",
                "chat_id", "chats", "to", "cc", "bcc", "email_to", "move_to", "topic"}
EXPRESSION = re.compile(r"\{\{.*?\}\}", re.DOTALL)
# A secret by its shape, typed into code or a text (security review of 7. 12.): a bearer's token, a JWT, keys and
# tokens of common services (sk-, ghp_/github_pat_, xox?-, AKIA, glpat-), a long run of random-looking characters
TOKEN = re.compile(r"(?<=Bearer )[A-Za-z0-9._~+/=-]{8,}"
                   r"|\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"
                   r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{12,}"
                   r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
                   r"|\bxox[abposr]-[A-Za-z0-9-]{8,}"
                   r"|\bAKIA[0-9A-Z]{16}\b|\bglpat-[A-Za-z0-9_-]{16,}"
                   r"|\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])[A-Za-z0-9_-]{32,}\b")
ADDRESS = re.compile(r"[a-z][a-z0-9+.-]*://[^\s\"'`<>{}]*"  # a URL, whole: its path and query may hold a secret
                     # (a webhook's path, a bot's token; security review of 7. 12.)
                     r"|[^\s@{}]+@[^\s@{}]+\.[a-z]{2,}"  # an e-mail address
                     r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"  # IPv4
                     r"|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,7}\b", re.IGNORECASE)  # IPv6 (three colons at least)


def _empty_of(value: Any) -> Any:
    """The empty value of the same kind: "", [] or {}; None for anything else."""
    if isinstance(value, str):
        return ""
    if isinstance(value, list):
        return []
    if isinstance(value, dict):
        return {}
    return None


def _without_addresses(text: str) -> str:
    """The text with each address and each secret in a token's shape taken out, its words kept (review, M6: Code's
    code stays); an expression {{ }} stays whole."""
    parts = EXPRESSION.split(text)
    kept = EXPRESSION.findall(text)
    clean = [TOKEN.sub("", BARE_HOST.sub("", ADDRESS.sub("", part))) for part in parts]
    return "".join(piece for pair in zip(clean, [*kept, ""]) for piece in pair)


def _scrubbed(value: Any, key: str | None = None) -> Any:
    """`value` without addresses or secrets, at any depth: a plain text under an address's or a secret's key emptied,
    a pair whose name says secret emptied of its value, any other text without its addresses."""
    if isinstance(value, dict):
        if set(value) == {"name", "value"} and SECRET_NAME.search(str(value.get("name") or "")):
            return {"name": value["name"], "value": _empty_of(value["value"])}
        return {name: _scrubbed(inner, str(name)) for name, inner in value.items()}
    if isinstance(value, list):
        return [_scrubbed(inner, key) for inner in value]
    if isinstance(value, str) and value:
        named = (key or "").lower()
        if (named in ADDRESS_KEYS or SECRET_NAME.search(named)) and not EXPRESSION.search(value):
            return ""
        return _without_addresses(value)
    return value


def _node(node: dict[str, Any], structure_only: bool) -> dict[str, Any]:
    kept = {key: copy.deepcopy(node[key]) for key in KEPT_KEYS if key in node}
    kept["credentials"] = {}
    settings = kept.get("settings") if isinstance(kept.get("settings"), dict) else {}
    settings.pop("on_failure", None)
    kept["settings"] = settings
    if structure_only:
        kept["params"] = {}
        return kept
    step = nodes.REGISTRY.get(node.get("type"))
    kinds = {param["name"]: param.get("kind") for param in (step.params if step else [])}
    params = {}
    for name, value in (kept.get("params") or {}).items():
        if kinds.get(name) in NAMING_KINDS or (node.get("type"), name) in NAMED_PLACES or SECRET_NAME.search(name):
            params[name] = _empty_of(value)
        else:
            params[name] = _scrubbed(value, name)
    kept["params"] = params
    return kept


def exported(definition: dict[str, Any], *, structure_only: bool) -> dict[str, Any]:
    """The definition as a file carries it (see the module)."""
    out = {key: copy.deepcopy(value) for key, value in definition.items()
           if key in DEFINITION_KEYS and key not in ("nodes", "notes")}
    out["nodes"] = [_node(node, structure_only) for node in definition.get("nodes", [])]
    if "notes" in definition:
        out["notes"] = [_note(note, structure_only) for note in definition["notes"] if isinstance(note, dict)]
    return out


def _note(note: dict[str, Any], structure_only: bool) -> dict[str, Any]:
    """A note as a file carries it (plan 62): where it is, its text cleaned as a field's, none with the structure."""
    kept = {key: copy.deepcopy(note[key]) for key in ("id", "step", "side", "position") if key in note}
    text = note.get("text") if isinstance(note.get("text"), str) else ""
    kept["text"] = "" if structure_only else _without_addresses(text)
    return kept


def to_file(name: str, definition: dict[str, Any], *, structure_only: bool, version: str) -> dict[str, Any]:
    return {"format": FORMAT, "kind": KIND, "exported_with": version, "structure_only": structure_only,
            "name": name, "definition": exported(definition, structure_only=structure_only)}


def read_file(data: Any) -> tuple[str, dict[str, Any]]:
    """(the name, the definition) of a workflow's file; Invalid says why it is none (a step this Flowyard does not
    know is named)."""
    refused = Invalid([FieldProblem("file", NOT_A_FILE)])
    if foreign.is_foreign(data):  # exported from n8n, or steps copied there (plan 79)
        name, definition = foreign.convert(data)
    elif not isinstance(data, dict) or data.get("kind") != KIND or data.get("format") != FORMAT:
        raise refused
    else:
        name, definition = data.get("name"), data.get("definition")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        raise refused
    errors, _unfinished = definitions.check(definition, full=False)
    if any(problem.message == definitions.NOT_A_DEFINITION for problem in errors):
        raise refused
    unknown = sorted({node["type"] for node in definition["nodes"] if node["type"] not in nodes.REGISTRY})
    if unknown:
        raise Invalid([FieldProblem("file", UNKNOWN_STEPS, {"types": ", ".join(unknown)})])
    definition = step_versions.upgrade(definition)  # a file of an older Flowyard (plan 66)
    for node in definition["nodes"]:  # a credential never comes in, not even from a file written by hand (plan 78)
        node["credentials"] = {}
    return name.strip(), definition
