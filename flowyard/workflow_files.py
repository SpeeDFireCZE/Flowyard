# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow's file, to move it between instances (plan 58; spec 2026-12-06 workflow export; the owner, 6. 12.:
without credentials and other internal data such as URLs, "really only the build of the steps").

Never in a file: the steps' credentials, pinned data, a start step's failure action (it names a workflow of this
instance), anything outside the definition (runs, versions, members, tags, the project, webhook tokens).

- Only the structure (the default): the steps (id, type, name, position, package, their settings On error and
  Retry), the connections, the packages; every field empty (its default), but for which outputs a step has.
- With the steps' settings: the fields kept, except what names this instance, its people, its places or a secret: a
  field that names another workflow or people, a webhook's or a form's path, a folder to move mail to, a field or a
  pair (header, query) named as a secret (key, token, password, …), but for a choice, a switch or a number (auth,
  max_tokens); a text under a key named as an address (host, server, path, to, …) is emptied, any other text loses its
  URLs, e-mail and IP addresses and host names (its words stay: Code's code). An expression {{ … }} is no address: what it
  names is data. Only the definition's known parts go; its sticky notes (plan 62) with their text cleaned as a field's,
  emptied when only the structure goes."""
from __future__ import annotations

import copy
import itertools
import re
import string
from typing import Any

from . import __version__, definitions, foreign, nodes, step_versions
from .engine import listed, notes, settings_of
from .engine.expressions import split
from .i18n_keys import N_
from .projects import FieldProblem, Invalid

FORMAT = 1
KIND = "flowyard-workflow"
MAX_NAME = 200
NOT_A_FILE = N_("This is no workflow file of Flowyard.")
UNKNOWN_STEPS = N_("This Flowyard does not know these steps: {types}")

KEPT_KEYS = ("id", "name", "type", "type_version", "position", "params", "credentials", "settings", "package")
NAMING_KINDS = ("workflow", "people")  # a field that names another workflow, or people of this instance
CHOSEN_KINDS = ("choice", "choices", "switch", "number")  # no secret, whatever the field is called
NAMED_PLACES = {("webhookTrigger", "path"), ("formTrigger", "path"), ("emailTrigger", "move_to"),
                ("jiraTrigger", "path")}  # plan 70
# only the known parts (review, M7; notes: plan 62)
DEFINITION_KEYS = ("engine_version", "nodes", "edges", "settings", "packages", "notes")
# A name that holds a secret: a field's, a header's, a query parameter's (review of plans 55-59, I2)
SECRET_NAME = re.compile(r"auth|token|key|secret|pass|cookie|signature|session|credential", re.IGNORECASE)
# Cleaning a text (GitHub's code scanning of 1.2.0: "a.a.a…" or "{{{{…" took time with its square; code review and
# security review of 1.2.1: patterns made to start only where a word does kept "x-ghp_…", "--db01.corp.local" and
# "alice@acme.fr,bob@acme.fr"): each kind is found in the text as it came, in time with its length, and found wide
# (the whole run of its characters), never narrower than 1.1.2's patterns; what all of them found goes, and again
# until nothing more goes. An expression {{ }} is found without a pattern and stays whole.
# A host name without a scheme (db01.corp.local, api.example.com): by its top-level name, so a property chain in
# code (item.json.name) is no host
HOST_RUN = re.compile(r"[a-z0-9.-]+", re.IGNORECASE)
TOP_LEVEL = r"\.(?:com|net|org|io|cz|sk|de|eu|at|ch|pl|uk|us|local|lan|internal|corp|home|intranet|dev|app|cloud)"
HOST_IN_RUN = re.compile(rf"(?<![a-z0-9-])[a-z0-9-]+{TOP_LEVEL}(?![a-z0-9_])", re.IGNORECASE)
ADDRESS_KEYS = {"host", "hostname", "server", "domain", "address", "url", "endpoint", "path", "new_path", "channel",
                "chat_id", "chats", "to", "cc", "bcc", "email_to", "move_to", "topic"}
# A secret by its shape, typed into code or a text (security review of 7. 12.): a bearer's token, a JWT, keys and
# tokens of common services (sk-, ghp_/github_pat_, xox?-, AKIA, glpat-), a long run of random-looking characters
# a bearer's token with all glued to it, to a space or a quote (an address too, after which 1.1.2 still took it)
BEARER = re.compile(r"(?<=Bearer )[^\s\"'`<>{}]{8,}")
HOST_END = re.compile(rf"{TOP_LEVEL}(?![a-z0-9_])", re.IGNORECASE)  # the end of a top-level name in a host's run
TOKEN_RUN = re.compile(r"[A-Za-z0-9_.-]+")
TOKEN_IN_RUN = re.compile(r"(?<![A-Za-z0-9_])(?:(?:sk|pk|rk)-[A-Za-z0-9_-]{12}|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20}"
                          r"|github_pat_[A-Za-z0-9_]{20}|xox[abposr]-[A-Za-z0-9-]{8}|AKIA[0-9A-Z]{16}"
                          r"|glpat-[A-Za-z0-9_-]{16})")
RANDOM_PART = re.compile(r"[A-Za-z0-9_-]{32,}")  # random-looking: a digit, a small and a capital letter in it
JWT_START = re.compile(r"(?:^|[-_])eyJ")  # where a JWT starts in a part of a run: where a word does, or after _
# A URL, whole (its path and query may hold a secret: a webhook's path, a bot's token; security review of 7. 12.),
# from where the run of its scheme's characters starts; an e-mail address with the runs on both sides of its @
SCHEME = frozenset(string.ascii_letters + string.digits + "+.-")
URL_TAIL = re.compile(r"[^\s\"'`<>{}]*")
DOMAIN_END = re.compile(r"\.[a-z]{2,}", re.IGNORECASE)
IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"  # IPv4
                r"|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){3,7}\b", re.IGNORECASE)  # IPv6 (three colons at least)
MAX_PASSES = 4  # what goes can leave a new one in place: again, a few times at most


def _empty_of(value: Any) -> Any:
    """The empty value of the same kind: "", [] or {}; None for anything else."""
    return type(value)() if isinstance(value, (str, list, dict)) else None


def _random(part: str) -> bool:
    return any(char.isdigit() for char in part) and any(char.islower() for char in part) \
        and any(char.isupper() for char in part)


def _email_char(char: str) -> bool:  # what an e-mail address's runs take: anything but a space, @, { or }
    return not char.isspace() and char not in "@{}"


def _urls(text: str) -> list[tuple[int, int]]:
    found, at = [], 0
    while (mark := text.find("://", at)) >= 0:
        start = mark
        while start > 0 and text[start - 1] in SCHEME:
            start -= 1
        # without a scheme too: it may be gone already (a bearer's token takes "x-https" of "Bearer x-https://…")
        end = URL_TAIL.match(text, mark + 3).end()  # type: ignore[union-attr]
        found.append((start, end))
        at = end
    return found


def _emails(text: str) -> list[tuple[int, int]]:
    found, at = [], 0
    while (mark := text.find("@", at)) >= 0:
        start, end = mark, mark + 1
        while start > 0 and _email_char(text[start - 1]):
            start -= 1
        while end < len(text) and _email_char(text[end]):
            end += 1
        # a name before its @ (code review of 1.2.1: @app.route, @pytest.mark, @jan.novak are code and words)
        if start < mark and DOMAIN_END.search(text, mark + 1, end):
            found.append((start, end))
        at = mark + 1
    return found


def _addresses(text: str) -> list[tuple[int, int]]:
    return [*_urls(text), *_emails(text), *(one.span() for one in IP.finditer(text))]


def _hosts(text: str) -> list[tuple[int, int]]:
    """A host's run to its last top-level name, and all of it when a "-" glues more on (code review of 1.2.1:
    "db01.corp.local-backup" kept "-backup"; "json.app.name" keeps ".name", as 1.1.2); a token glued after it is found
    in the same text (_spans)."""
    found = []
    for run in HOST_RUN.finditer(text):
        if HOST_IN_RUN.search(run[0]):
            last = max(one.end() for one in HOST_END.finditer(run[0]))
            found.append((run.start(), run.end() if run[0][last:last + 1] == "-" else run.start() + last))
    return found


def _jwt(run: str) -> bool:
    """A JWT in the run: eyJ where a word starts, then three parts of 5 characters at least (an unsigned one: none in
    the third), looked for part by part in linear time (code review of 1.2.1: "eyJ" and two dots took
    item.json.surveyJson.answers)."""
    parts = run.split(".")
    for at, part in enumerate(parts[:-2]):
        first = JWT_START.search(part)
        if first and len(part) - first.end() >= 5 and len(parts[at + 1]) >= 5 \
                and (len(parts[at + 2]) >= 5 or not parts[at + 2]):
            return True
    return False


def _token_run(run: str) -> bool:
    return bool(TOKEN_IN_RUN.search(run)) or _jwt(run) or any(_random(part[0]) for part in RANDOM_PART.finditer(run))


def _tokens(text: str) -> list[tuple[int, int]]:
    return [*(one.span() for one in BEARER.finditer(text)),
            *(one.span() for one in TOKEN_RUN.finditer(text) if _token_run(one[0]))]


def _spans(text: str) -> list[tuple[int, int]]:
    """Where an address, a host or a token is: each kind found in the same text, none taken out before another looks
    (one taken first could take a piece of the next one along and leave its rest too short to be known)."""
    return [*_addresses(text), *_hosts(text), *_tokens(text)]


def _without_spans(text: str, spans: list[tuple[int, int]]) -> str:
    kept, at = [], 0
    for start, end in sorted(spans):
        if start > at:
            kept.append(text[at:start])
        at = max(at, end)
    kept.append(text[at:])
    return "".join(kept)


def _cleaned(text: str) -> str:
    for _ in range(MAX_PASSES):
        cleaner = _without_spans(text, _spans(text))
        if cleaner == text:
            break
        text = cleaner
    return text


def _after_expression(part: str) -> str:
    """A text right after an expression that starts with an address's @: the expression is its name
    ({{ $json.login }}@acme.cz; code review of 1.2.1: its domain stayed), so the rest of the address goes."""
    end = 1
    while end < len(part) and _email_char(part[end]):
        end += 1
    return part[end:] if part.startswith("@") and DOMAIN_END.search(part, 1, end) else part


def _without_addresses(text: str) -> str:
    """The text with each address and each secret in a token's shape taken out, its words kept (review, M6: Code's
    code stays); an expression {{ }} stays whole."""
    parts, kept = split(text)
    clean = [_cleaned(_after_expression(part) if at else part) for at, part in enumerate(parts)]
    return "".join(piece for pair in zip(clean, [*kept, ""]) for piece in pair)


def _scrubbed(value: Any, key: str) -> Any:
    """`value` without addresses or secrets, at any depth: a plain text under an address's or a secret's key emptied,
    a pair whose name says secret emptied of its value, any other text without its addresses."""
    if isinstance(value, dict):
        if set(value) == {"name", "value"} and SECRET_NAME.search(str(value.get("name") or "")):
            return {"name": value["name"], "value": _empty_of(value["value"])}
        return {name: _scrubbed(inner, str(name)) for name, inner in value.items()}
    if isinstance(value, list):
        return [_scrubbed(inner, key) for inner in value]
    if isinstance(value, str) and value:
        named = key.lower()
        if (named in ADDRESS_KEYS or SECRET_NAME.search(named)) and not split(value)[1]:
            return ""
        return _without_addresses(value)
    return value


def _node(node: dict[str, Any], structure_only: bool) -> dict[str, Any]:
    kept = {key: copy.deepcopy(node[key]) for key in KEPT_KEYS if key in node}
    kept["credentials"] = {}
    kept["settings"] = settings_of(kept)
    kept["settings"].pop("on_failure", None)
    step = nodes.REGISTRY.get(node.get("type"))
    if structure_only:
        kept["params"] = _outputs(step, node.get("params") or {}) if step else {}
        return kept
    kinds = {param["name"]: param.get("kind") for param in (step.params if step else [])}
    params = {}
    for name, value in (kept.get("params") or {}).items():
        if kinds.get(name) in CHOSEN_KINDS:
            params[name] = _without_addresses(value) if isinstance(value, str) else value
        elif kinds.get(name) in NAMING_KINDS or (node.get("type"), name) in NAMED_PLACES or SECRET_NAME.search(name):
            params[name] = _empty_of(value)
        else:
            params[name] = _scrubbed(value, name)
    kept["params"] = params
    return kept


def _outputs(step: Any, params: dict[str, Any]) -> dict[str, Any]:
    """What a step's fields say of its outputs, emptied: Switch's cases, each with its number only, and Other turned off.
    Its connections go with the structure, and one from a case that is not there no save takes (audit of 24. 12. 2026)."""
    kept: dict[str, Any] = {name: False for name in step.optional_outputs.values() if params.get(name) is False}
    param = next((one for one in step.params if one["name"] == step.counted_outputs), None)
    if param and isinstance(params.get(param["name"]), list):
        blank = {column["name"]: column["choices"][0] if column["kind"] == "choice" else "" for column in param["columns"]}
        kept[param["name"]] = [{**blank, "id": row["id"]} for row in params[param["name"]] if isinstance(row, dict) and "id" in row]
    return kept


def exported(definition: dict[str, Any], *, structure_only: bool) -> dict[str, Any]:
    """The definition as a file carries it (see the module)."""
    out = {key: copy.deepcopy(value) for key, value in definition.items()
           if key in DEFINITION_KEYS and key not in ("nodes", "notes")}
    out["nodes"] = [_node(node, structure_only) for node in definition.get("nodes", [])]
    if "notes" in definition:
        out["notes"] = [_note(note, structure_only) for note in listed(definition, "notes")]
    return out


def _note(note: dict[str, Any], structure_only: bool) -> dict[str, Any]:
    """A note as a file carries it (plan 62): where it is, its text cleaned as a field's, none with the structure."""
    kept = {key: copy.deepcopy(note[key]) for key in ("id", "step", "side", "position") if key in note}
    text = note.get("text") if isinstance(note.get("text"), str) else ""
    kept["text"] = "" if structure_only else _without_addresses(text)
    return kept


def to_file(name: str, definition: dict[str, Any], *, structure_only: bool) -> dict[str, Any]:
    return {"format": FORMAT, "kind": KIND, "exported_with": __version__, "structure_only": structure_only,
            "name": name, "definition": exported(definition, structure_only=structure_only)}


def add_note(definition: dict[str, Any], step: str, text: str) -> None:
    """One more note at a step of a file that is brought in, unless there are as many as there may be."""
    there = definition.setdefault("notes", [])
    if not isinstance(there, list) or len(there) >= notes.MAX_NOTES:  # a file written by hand may hold anything there
        return
    taken = [note.get("id") for note in there if isinstance(note, dict)]
    free = next(name for number in itertools.count(1) if (name := f"note{number}") not in taken)
    there.append({"id": free, "step": step, "side": "top", "text": text[:notes.MAX_TEXT]})


def _without_emptied_choices(node: dict[str, Any]) -> None:
    """The files of 1.2.2 and before have the choices named as a secret empty, which no choice is: each its default, but no
    Auth is known to have been none, so the start asks for the first there is."""
    for param in nodes.REGISTRY[node["type"]].params:
        if param["kind"] == "choice" and node["params"].get(param["name"]) == "":
            del node["params"][param["name"]]
            if param["name"] == "auth":
                node["params"]["auth"] = param["choices"][1]


def read_file(data: Any, zone: str = "UTC") -> tuple[str, dict[str, Any]]:
    """(the name, the definition) of a workflow's file; Invalid says why it is none (a step this Flowyard does not
    know is named). `zone`: the instance's time zone, for the dates of a file from n8n."""
    refused = Invalid([FieldProblem("file", NOT_A_FILE)])
    if foreign.is_foreign(data):  # exported from n8n, or steps copied there (plan 79)
        name, definition = foreign.convert(data, zone)
    elif not isinstance(data, dict) or data.get("kind") != KIND or data.get("format") != FORMAT:
        raise refused
    else:
        name, definition = data.get("name"), data.get("definition")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        raise refused
    errors, _unfinished = definitions.check(definition, full=False)
    if any(problem.message == definitions.NOT_A_DEFINITION for problem in errors):
        raise refused
    if any(problem.message == definitions.TOO_MANY for problem in errors):
        raise Invalid([FieldProblem("file", problem.message, problem.values) for problem in errors])
    unknown = sorted({node["type"] for node in definition["nodes"] if node["type"] not in nodes.REGISTRY})
    if unknown:
        raise Invalid([FieldProblem("file", UNKNOWN_STEPS, {"types": ", ".join(unknown)})])
    definition = step_versions.upgrade(definition)  # a file of an older Flowyard (plan 66)
    for node in definition["nodes"]:  # a credential never comes in, not even from a file written by hand (plan 78)
        node["credentials"] = {}
        _without_emptied_choices(node)
    return name.strip(), definition
