# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow exported from n8n, or steps copied in its editor (plan 79; the owner, 11. 12. 2026), as a definition of
Flowyard: each node by its mapper (flowyard/foreign/steps.py), a node with no counterpart as No operation of the same
name with a note saying what it was and its settings, the connections by the outputs and inputs in n8n's order, the
node's settings (turned off, retries, what a failure does, its notes), sticky notes as free notes; whatever else a node
holds is said in its note. Never a credential, a webhook's id, pinned data or the other tool's ids. The export's format,
for interoperability (the owner, 11. 12.); nothing of n8n's code or texts."""
from __future__ import annotations

import json
import re
from typing import Any

from .. import definitions, i18n, nodes
from ..engine import loops
from ..i18n_keys import N_
from ..masking import MASK
from ..nodes.values import as_dict
from ..projects import FieldProblem, Invalid
from ..whole_numbers import is_number
from .after import adjust
from .steps import JAVASCRIPT_LEFT, MAPPERS, PARTLY, Made, Said, names_a_secret, whole

NO_COUNTERPART = N_("From n8n: {type} has no step in Flowyard yet; set up what it did. Its settings: {settings}")
# a node's own keys taken (or dropped on purpose: ids, a webhook's id, credentials); any other is said in its note
NODE_KEYS = ("parameters", "type", "typeVersion", "position", "id", "name", "webhookId", "credentials", "retryOnFail",
             "maxTries", "waitBetweenTries", "onError", "continueOnFail", "disabled", "notes", "notesInFlow")
ON_ERROR = {"continueRegularOutput": "continue", "continueErrorOutput": "error_output"}
IMPORTED = N_("Imported workflow")
CREDENTIAL_AGAIN = N_("From n8n: choose its credential here again; in n8n: {credentials}.")
NOT_ONE = N_("This is no workflow file of Flowyard.")  # as workflow_files.NOT_A_FILE
OWN_PREFIX = "n8n-nodes-base."
STICKY = OWN_PREFIX + "stickyNote"
MAX_DEPTH = 100  # of the file; a node's settings are about ten levels deep
MAX_NOTES, MAX_NOTE_TEXT, MAX_NAME = 200, 1000, 200
X_SCALE = 1.5  # n8n's nodes are squares about 100 wide, Flowyard's steps 220: the same spacing would overlap


def is_foreign(data: Any) -> bool:
    """Whether `data` is n8n's: nodes with a name and a dotted type, and connections by the nodes' names."""
    return isinstance(data, dict) and isinstance(data.get("nodes"), list) and bool(data["nodes"]) \
        and isinstance(data.get("connections"), dict) \
        and all(isinstance(node, dict) and isinstance(node.get("name"), str) and isinstance(node.get("type"), str)
                and "." in node["type"] for node in data["nodes"])


def _said(key: str, **values: Any) -> str:
    return i18n.translate_with(key, None, **values)


def _version(node: dict[str, Any]) -> float:
    try:
        return float(node.get("typeVersion", 1))
    except (TypeError, ValueError):
        return 1.0


def _masked(value: Any, key: str = "") -> Any:
    """A node's settings for its note: a value typed under a secret's name hidden (code review of 1.2.0, I3), in a row of
    a name and a value too, as a header Authorization is (audit of 24. 12. 2026); an expression (=…) is no secret, it
    stays."""
    if isinstance(value, dict):
        named = str(value.get("name") or value.get("key") or "")
        return {name: _masked(one, named if name == "value" else str(name)) for name, one in value.items()}
    if isinstance(value, list):
        return [_masked(one, key) for one in value]
    typed = value not in (None, "", False) and not (isinstance(value, str) and value.startswith("="))
    return MASK if typed and names_a_secret(key) else value


def _placeholder(node: dict[str, Any]) -> str:
    return _said(NO_COUNTERPART, type=node["type"].removeprefix(OWN_PREFIX),
                 settings=json.dumps(_masked(node.get("parameters") or {}), ensure_ascii=False))


def _settings(node: dict[str, Any], made: Made, said: Said) -> dict[str, Any]:
    said.rest(node, NODE_KEYS)
    settings: dict[str, Any] = {}
    retries = whole(node.get("maxTries"), 1, 6, 3) - 1  # there every try is counted, here those after the first
    if node.get("retryOnFail") is True and retries:
        wait = whole(whole(node.get("waitBetweenTries"), 0, 10**7, 1000) / 1000, 1, 60, 1)
        settings["retry"] = {"max": retries, "wait_seconds": wait}
    on_error = ON_ERROR.get(str(node.get("onError"))) or ("continue" if node.get("continueOnFail") is True else None)
    if on_error:
        settings["on_error"] = on_error
    if node.get("disabled") is True and not nodes.REGISTRY[made.type].is_trigger():
        settings["disabled"] = True
    return settings


def _position(node: dict[str, Any]) -> list[int]:
    place = node.get("position")
    if isinstance(place, list) and len(place) == 2 and all(map(is_number, place)):
        return [round(place[0] * X_SCALE), round(place[1])]
    return [0, 0]


def _credentials(node: dict[str, Any]) -> list[str]:
    """Which credentials the node used in n8n (their kinds and names, never more: a file holds no secret)."""
    found = as_dict(node.get("credentials"))
    named = [f"{kind} “{as_dict(one).get('name')}”" if as_dict(one).get("name") else str(kind)
             for kind, one in found.items()]
    return [_said(CREDENTIAL_AGAIN, credentials=", ".join(named))] if named else []


def _note_text(said: Said, sentences: list[str]) -> str:
    lines = [*sentences, *(_said(key, **values) for key, values in said.sentences)]
    if said.dropped:
        lines.append(_said(PARTLY, settings=", ".join(dict.fromkeys(said.dropped))))
    if said.fields:
        lines.append(_said(JAVASCRIPT_LEFT, fields=", ".join(said.fields)))
    return "\n".join(lines)[:MAX_NOTE_TEXT]


class _Built:
    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.made: dict[str, tuple[str, Made, bool]] = {}  # name -> (id, made, a placeholder)
        self.notes: list[dict[str, Any]] = []
        self.taken: set[str] = set()  # the names as Flowyard compares them: stripped, any case

    def own_name(self, given: str) -> str:
        """A name of its own: n8n tells "Set" from "set " and "set", Flowyard does not (code review of 1.2.0, M4). And one
        a step may have here, as the editor makes it of what is typed (graph.nameOf): the joiner inside an emoji, or a
        blank of a web page, refused the whole file."""
        seen = "".join(char for char in re.sub(r"\s", " ", given) if char.isprintable()).strip()
        base = seen[:definitions.MAX_NAME].strip() or "Step"
        name, number = base, 1
        while name.casefold() in self.taken:
            number += 1
            name = f"{base[:definitions.MAX_NAME - len(str(number)) - 1]} {number}"
        self.taken.add(name.casefold())
        return name

    def note(self, text: str, **place: Any) -> None:
        text = "".join(char for char in text if char.isprintable() or char in "\n\r\t")[:MAX_NOTE_TEXT].strip()
        if text and len(self.notes) < MAX_NOTES:
            self.notes.append({"id": f"note{len(self.notes) + 1}", "text": text, **place})


def _step(built: _Built, node: dict[str, Any]) -> None:
    if not node["name"].strip() or node["name"] in built.made:
        raise Invalid([FieldProblem("file", NOT_ONE)])
    name = built.own_name(node["name"])
    said = Said()
    mapper = MAPPERS.get(node["type"].removeprefix(OWN_PREFIX)) if node["type"].startswith(OWN_PREFIX) else None
    try:
        made = mapper(as_dict(node.get("parameters")), _version(node), said) if mapper else None
    except (TypeError, ValueError, ArithmeticError, LookupError, AttributeError):  # settings of another shape than its own
        made = None
    placeholder = made is None
    sentences = []
    if placeholder:  # its settings are all in the note: none is said twice
        said = Said()
        made, sentences = Made("noOp", {}), [_placeholder(node)]
    step_id = f"n{len(built.nodes) + 1}"
    built.nodes.append({"id": step_id, "name": name, "type": made.type, "type_version": nodes.REGISTRY[made.type]
                        .type_version, "position": _position(node), "params": made.params, "credentials": {},
                        "settings": _settings(node, made, said)})
    built.made[node["name"]] = (step_id, made, placeholder)
    built.note(_note_text(said, sentences + _credentials(node)), step=step_id, side="top")
    if isinstance(node.get("notes"), str):
        built.note(node["notes"], step=step_id, side="bottom")


def _output(made: Made, placeholder: bool, index: int, on_error: str | None) -> str | None:
    if placeholder:
        return "main"
    if index < len(made.outputs):
        return made.outputs[index]
    return "error" if on_error == "error_output" and index == len(made.outputs) else None


def _input(made: Made, placeholder: bool, index: Any) -> str | None:
    if placeholder:
        return "main"
    index = index if isinstance(index, int) and not isinstance(index, bool) else 0
    return made.inputs[index] if 0 <= index < len(made.inputs) else None


def _edges(built: _Built, connections: dict[str, Any]) -> list[dict[str, str]]:
    edges: dict[tuple[str, str, str, str], None] = {}
    by_id = {node["id"]: node for node in built.nodes}
    for source, kinds in connections.items():
        if source not in built.made or not isinstance(kinds, dict) or not isinstance(kinds.get("main"), list):
            continue
        from_id, made, placeholder = built.made[source]
        for index, targets in enumerate(kinds["main"]):
            output = _output(made, placeholder, index, by_id[from_id]["settings"].get("on_error"))
            for target in targets if isinstance(targets, list) and output else []:
                if not isinstance(target, dict) or not isinstance(target.get("node"), str) or target["node"] not in built.made:
                    continue
                to_id, to_made, to_placeholder = built.made[target["node"]]
                into = _input(to_made, to_placeholder, target.get("index", 0))
                if into is not None:
                    edges[(from_id, output, to_id, into)] = None
                    if len(edges) > definitions.MAX_EDGES:
                        raise _too_many()
    listed = [{"from": one, "output": out, "to": to, "input": into} for one, out, to, into in edges]
    return _ways_back(built, listed)


def _ways_back(built: _Built, edges: list[dict[str, str]]) -> list[dict[str, str]]:
    """A connection into a Loop from a step its batch leads to is the batch's way back (n8n has one input)."""
    for loop in [node["id"] for node in built.nodes if node["type"] == "loop"]:
        inside = loops.body(loop, edges)
        for edge in edges:
            if edge["to"] == loop and edge["from"] in inside:
                edge["input"] = "back"
    unique = {tuple(edge.values()): edge for edge in edges}  # a way back may now repeat another connection
    return list(unique.values())


def _too_many() -> Invalid:
    return Invalid([FieldProblem("file", definitions.TOO_MANY, {"steps": definitions.MAX_STEPS, "edges": definitions.MAX_EDGES})])


def convert(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(the name, the definition) of n8n's file (see the module); Invalid when it is none Flowyard can read."""
    found = [node for node in data["nodes"] if node["type"] != STICKY]
    if len(found) > definitions.MAX_STEPS or len(data["nodes"]) > definitions.MAX_STEPS + MAX_NOTES:
        raise _too_many()
    if definitions.too_deep(data, MAX_DEPTH):
        raise Invalid([FieldProblem("file", NOT_ONE)])
    built = _Built()
    for node in found:
        _step(built, node)
    edges = _edges(built, data["connections"])
    named = {step["id"]: step["name"] for step in built.nodes}
    adjust(built.nodes, {step_id: made for step_id, made, _placeholder in built.made.values()}, edges,
           {name: named[step_id] for name, (step_id, _made, _placeholder) in built.made.items()})
    for sticky in (node for node in data["nodes"] if node["type"] == STICKY):
        content = as_dict(sticky.get("parameters")).get("content")
        if isinstance(content, str):
            built.note(content, position=_position(sticky))
    name = data.get("name") if isinstance(data.get("name"), str) and data["name"].strip() else _said(IMPORTED)
    definition = {"engine_version": 1, "nodes": built.nodes, "edges": edges, "settings": {}, "notes": built.notes}
    return name.strip()[:MAX_NAME], definition
