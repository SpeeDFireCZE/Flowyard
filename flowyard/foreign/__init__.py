# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow exported from n8n, or steps copied in its editor (plan 79; the owner, 11. 12. 2026), as a definition of
Flowyard: each node by its mapper (MAPPERS, of the modules beside), the connections by the outputs and inputs in n8n's order
(wires.py), what reads the data reading them where they are here (after.py), the node's settings (turned off, retries, what a
failure does, its notes), sticky notes as free notes; whatever else a node holds is said in its note.

A node with no counterpart, or with settings its step here does not take, becomes a placeholder: a step of the same name that
stops the run, with a note saying what it was and its settings. It was one that does nothing and passed every item on: what
deletes behind an unknown comparison ran for all of them (review of plan 89). One node never costs the whole file.

Never a credential, a webhook's id, pinned data or the other tool's ids. The export's format, for interoperability (the owner,
11. 12.); nothing of n8n's code or texts."""
from __future__ import annotations

import copy
import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import available_timezones

from .. import definitions, i18n, nodes
from ..engine import loops
from ..i18n_keys import N_
from ..models.workflows import MAX_WEBHOOK_PATH, PATH_KINDS
from ..nodes.base import ERROR
from ..nodes.values import as_dict
from ..projects import FieldProblem, Invalid
from ..text_keys import folded_path, free_path
from ..whole_numbers import is_number
from . import after, calls, data, databases, fields, rounds, schedules, services, steps, typed, web, wires
from .made import Given, Made, NoStep, Said, listed, on_one_line, readable, whole

MAPPERS = {**steps.MAPPERS, **fields.MAPPERS, **calls.MAPPERS, **web.MAPPERS, **schedules.MAPPERS, **data.MAPPERS,
           **databases.MAPPERS, **services.MAPPERS}
NO_COUNTERPART = N_("From n8n: {type} has no step in Flowyard yet; set up what it did, the run stops here until then.")
NOT_FITTING = N_("From n8n: {type} does not fit the step it is here ({problem}); set it up, the run stops here until then.")
NOT_PAIRED = N_("From n8n: {type} paired its two inputs by {fields}, which the two hold in different places here; set it up, the run "
                "stops here until then.")
ITS_SETTINGS = N_("Its settings there: {settings}")
OFF_ONE_WAY = N_("From n8n: it is turned off, and there such a node passes on only what came to its first input, to its first output: its "
                 "connections with {steps} are left out.")
MORE_NOTES = N_("From n8n: a workflow has at most {most} notes here, so {count} more are left out. Steps whose note is among them: {steps}")
STOPS = N_("This step came from n8n as {type} and nobody has set it up yet.")
SECRET_STAYS = N_("From n8n: {fields} may hold a typed password, which stays in the workflow: put it into a credential or a variable.")
PARTLY = N_("From n8n: these of its settings have no counterpart here: {settings}")
JAVASCRIPT_LEFT = N_("From n8n: check {fields}: their expressions still hold JavaScript.")
MISSING = N_("From n8n: this step reads {fields}, which nothing here gives: check it.")
MIXED = N_("From n8n: this step reads {fields}, which the steps before it hold in different places here: check it.")
RENAMED = N_("From n8n: this step takes the whole item, and these of its fields have other names here: {fields}: check it.")
CAME_TOO = N_("From n8n: this step takes the whole item, and here it holds also what came to {fields}: check it.")
OTHER_ZONE = N_("From n8n: its times were in the time zone {theirs}; here they are in the instance's, {ours}.")
LED = N_("From n8n: its connections there, by the numbers of its inputs and outputs: {ways}")
WORKFLOW_SETTINGS = N_("From n8n: these settings of the whole workflow did not come along: {settings}. What runs when it fails is chosen in its "
                       "start step here (Action on failure); how long it may run is a setting of the instance.")
OF_THE_WORKFLOW = ("errorWorkflow", "executionTimeout")
OTHER_PATH = N_("Its path is {new} here: another start has {path} already.")
# a node's own keys taken (or dropped on purpose: ids, a webhook's id, credentials); any other is said in its note
NODE_KEYS = ("parameters", "type", "typeVersion", "position", "id", "name", "webhookId", "credentials", "retryOnFail",
             "maxTries", "waitBetweenTries", "onError", "continueOnFail", "disabled", "notes", "notesInFlow")
# settings that say how the node itself goes about it; its credential is said by itself
OF_THE_NODE = ("resource", "operation", "authentication", "genericAuthType", "nodeCredentialType", "protocol", "guildId", "sendTo",
               "jsonParameters")
ON_ERROR = {"continueRegularOutput": "continue", "continueErrorOutput": "error_output"}
IMPORTED = N_("Imported workflow")
CREDENTIAL_AGAIN = N_("From n8n: choose its credential here again; in n8n: {credentials}.")
FORM_LOGIN = N_("From n8n: the form asks for a name and a password: set them in the window of this step; in n8n: {credentials}.")
NOT_ONE = N_("This is no workflow file of Flowyard.")  # as workflow_files.NOT_A_FILE
OWN_PREFIX = "n8n-nodes-base."
STICKY = OWN_PREFIX + "stickyNote"
MAX_DEPTH = 100  # of the file; a node's settings are about ten levels deep
MAX_NOTES, MAX_NOTE_TEXT, MAX_NAME = 200, 1000, 200
MAX_PLACE = 10**6  # of a step on the canvas, either way
X_SCALE = 1.5  # n8n's nodes are squares about 100 wide, Flowyard's steps 220: the same spacing would overlap
BELOW = 110  # a second step for one node, under the first


def is_foreign(data: Any) -> bool:
    """Whether `data` is n8n's: nodes with a name and a dotted type, and connections by the nodes' names."""
    return isinstance(data, dict) and isinstance(data.get("nodes"), list) and bool(data["nodes"]) \
        and isinstance(data.get("connections"), dict) \
        and all(isinstance(node, dict) and isinstance(node.get("name"), str) and isinstance(node.get("type"), str)
                and "." in node["type"] for node in data["nodes"])


def _sentence(key: str, **values: Any) -> str:
    return i18n.translate_with(key, None, **values)


def _version(node: dict[str, Any]) -> float:
    try:
        return float(node.get("typeVersion", 1))
    except (TypeError, ValueError):
        return 1.0


def _kind(node: dict[str, Any]) -> str:
    return node["type"].removeprefix(OWN_PREFIX)


# --- a note's words ---------------------------------------------------------------------------------------------------

def _credentials(node: dict[str, Any], made: Made) -> list[str]:
    """Which credentials the node used in n8n (their kinds and names, never more: a file holds no secret)."""
    found = as_dict(node.get("credentials"))
    named = [f"{kind} “{as_dict(one).get('name')}”" if as_dict(one).get("name") else str(kind)
             for kind, one in found.items()]
    if not named:
        return []
    return [_sentence(FORM_LOGIN if made.type == "formTrigger" else CREDENTIAL_AGAIN, credentials=", ".join(named))]


# --- a node -----------------------------------------------------------------------------------------------------------

def _mapped(node: dict[str, Any], settings: Given, said: Said) -> tuple[Made | None, NoStep | None]:
    """(what the node becomes, why its settings have no step here); neither when it has no counterpart, or settings of another
    shape than its own."""
    mapper = MAPPERS.get(_kind(node)) if node["type"].startswith(OWN_PREFIX) else None
    try:
        return mapper(settings, _version(node), said) if mapper else None, None
    except NoStep as why:
        return None, why
    except (TypeError, ValueError, ArithmeticError, LookupError, AttributeError):
        return None, None


def _settings(node: dict[str, Any], made: Made) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    retries = whole(node.get("maxTries"), 1, 6, 3) - 1  # there every try is counted, here those after the first
    if node.get("retryOnFail") is True and retries:
        wait = whole(whole(node.get("waitBetweenTries"), 0, 10**7, 1000) / 1000, 1, 60, 1)
        settings["retry"] = {"max": retries, "wait_seconds": wait}
    on_error = ON_ERROR.get(str(node.get("onError"))) or ("continue" if node.get("continueOnFail") is True else None)
    if on_error:
        settings["on_error"] = on_error
    if node.get("disabled") is True:  # no start is turned off here: one that was becomes a placeholder (_misfit)
        settings["disabled"] = True
    return settings


def _position(node: dict[str, Any]) -> list[int]:
    place = node.get("position")
    if isinstance(place, list) and len(place) == 2 and all(map(is_number, place)):
        x, y = (max(-MAX_PLACE, min(MAX_PLACE, one)) for one in place)
        return [round(x * X_SCALE), round(y)]
    return [0, 0]


@dataclass
class _Node:
    """What a node of the file became: its steps, one behind the other, the last of which gives its items."""
    given: dict[str, Any]
    steps: list[after.Step]
    said: Said  # of its settings
    around: Said = field(default_factory=Said)  # of all else, whatever it becomes: its connections, its own keys, its path
    placeholder: str = ""  # why it is one, for its note
    settings: str = ""  # what they were there, when it is one

    @property
    def first(self) -> after.Step:
        return self.steps[0]

    @property
    def off(self) -> bool:
        return self.given.get("disabled") is True

    def output(self, number: int) -> str | None:
        """What its output with n8n's number is here; None when there is none."""
        if self.placeholder:
            return "main"
        last = self.steps[-1]
        outputs = (*last.made.outputs, *((ERROR,) if last.step["settings"].get("on_error") == "error_output" else ()))
        return outputs[number] if number < len(outputs) else None

    def input(self, number: int) -> str | None:
        """As output() has it."""
        if self.placeholder:
            return "main"
        inputs = self.first.made.inputs
        return inputs[number] if 0 <= number < len(inputs) else None

    def note(self) -> str:
        """All that is to be said of it; its settings last, as they may be long."""
        said, around = self.said, self.around
        lines = [self.placeholder, *_credentials(self.given, self.first.made)]
        lines += [_sentence(key, **values) for key, values in said.sentences + around.sentences]
        if dropped := said.dropped + around.dropped:
            lines.append(_sentence(PARTLY, settings=listed(dropped)))
        lines += [_sentence(key, fields=listed(names)) for key, names in (
            (JAVASCRIPT_LEFT, said.fields), (MISSING, said.missing), (MIXED, said.mixed), (RENAMED, said.renamed), (CAME_TOO, said.more)) if names]
        if self.settings:
            lines.append(_sentence(ITS_SETTINGS, settings=self.settings))
        return "\n".join(filter(None, lines))[:MAX_NOTE_TEXT]

    def problem(self) -> definitions.Problem | None:
        """Why no workflow takes its steps as they are."""
        return next((problem for one in self.steps for problem in definitions.of_step(one.step)), None)

    def becomes_placeholder(self, why: str, **values: Any) -> None:
        """Its first step stops the run, and never goes on after its error."""
        kind = _kind(self.given)
        self.placeholder = _sentence(why, type=kind, **values)
        self.settings = json.dumps(typed.hidden(self.given.get("parameters") or {}), ensure_ascii=False)
        self.said.forget()  # its settings are all in the note: none is said twice
        words = json.dumps(_sentence(STOPS, type=kind[:200]), ensure_ascii=False)
        del self.steps[1:]
        self.first.becomes(Made("code", {"mode": "all", "code": f"throw new Error({words});"}))
        self.first.step["settings"] = {"disabled": True} if self.off else {}

    def say_what_is_left(self, settings: Given) -> None:
        """The settings its mapper did not ask for, and the typed secrets that stay in its steps; a call says those itself (calls.py)."""
        self.said.rest(settings, (*settings.asked, *OF_THE_NODE))
        found = [name for one in self.steps if one.made.type != "httpRequest" for name in typed.names_in(one.made.params)]
        if secrets := [*self.said.typed, *found]:
            self.said.say(SECRET_STAYS, fields=listed(secrets))


class _Built:
    """The nodes as they become steps, one after another."""

    def __init__(self, zone: str) -> None:
        self.nodes: dict[str, _Node] = {}  # by n8n's names
        self.zone = zone  # of the workflow there
        self.taken: set[str] = set()  # the names as Flowyard compares them: stripped, any case
        self.numbers: Counter[str] = Counter()  # how many of a name there are

    def steps(self) -> list[after.Step]:
        return [step for node in self.nodes.values() for step in node.steps]

    def _own_name(self, given: str) -> str:
        """A name of its own: n8n tells "Set" from "set " and "set", Flowyard does not (code review of 1.2.0, M4). And one
        a step may have here, as the editor makes it of what is typed (graph.nameOf): the joiner inside an emoji, or a
        blank of a web page, refused the whole file."""
        base = on_one_line(given).strip()[:definitions.MAX_NAME].strip() or "Step"
        name = base
        while name.casefold() in self.taken:
            self.numbers[base.casefold()] += 1
            number = self.numbers[base.casefold()] + 1
            name = f"{base[:definitions.MAX_NAME - len(str(number)) - 1]} {number}"
        self.taken.add(name.casefold())
        return name

    def _steps_of(self, node: dict[str, Any], made: Made | None, said: Said) -> list[after.Step]:
        """The step the node becomes, and the ones behind it (Made.then), each under the one before."""
        x, y = _position(node)
        found, before = [], len(self.steps())
        while made is not None:
            number = before + len(found) + 1
            if number > definitions.MAX_STEPS:
                raise wires.too_many()
            for param in nodes.REGISTRY[made.type].params:  # what a step must have, as the editor gives it to a new one
                if param.get("required") and param["name"] not in made.params and param.get("default"):
                    made.params[param["name"]] = copy.deepcopy(param["default"])
            found.append(after.Step({
                "id": f"n{number}", "name": self._own_name(node["name"]), "type": made.type,
                "type_version": nodes.REGISTRY[made.type].type_version, "position": [x, y + BELOW * len(found)],
                "params": made.params, "credentials": {}, "settings": _settings(node, made)}, made, said))
            made = made.then
        return found

    def _misfit(self, node: _Node) -> definitions.Problem | None:
        """Why no workflow here takes the steps of the node beside those there are."""
        kind = node.first.made.type
        if kind == "calledByWorkflow" and any(one.first.made.type == kind for one in self.nodes.values()):
            return definitions.Problem(None, None, definitions.ONE_CALL_TRIGGER)
        return node.problem()

    def add(self, given: dict[str, Any]) -> None:
        if not given["name"].strip() or given["name"] in self.nodes:
            raise Invalid([FieldProblem("file", NOT_ONE)])
        said, settings = Said(zone=self.zone), Given(as_dict(given.get("parameters")))
        made, why = _mapped(given, settings, said)
        if made is not None and made.type == loops.LOOP and given.get("disabled") is True:  # it only passes on what came
            made = Made("limit", {"count": made.params["batch_size"]}, adds=())
            said.renamed_param("batch_size", "count")
        once = made is not None and made.inputs == ("main",) and given.get("executeOnce") is True
        if once:  # with its first item alone
            made = Made("limit", {"count": 1}, adds=(), then=made)
        node = _Node(given, self._steps_of(given, made or Made("code", {}), said), said)
        if made is None and why is None:
            node.becomes_placeholder(NO_COUNTERPART)
        elif problem := why or self._misfit(node):
            node.becomes_placeholder(NOT_FITTING, problem=_sentence(problem.message, **problem.values))
        else:
            node.say_what_is_left(settings)
        known = (*NODE_KEYS, "executeOnce") if once and not node.placeholder else NODE_KEYS
        node.around.rest({name: value for name, value in given.items() if value is not False}, known)
        self.nodes[given["name"]] = node


# --- the whole --------------------------------------------------------------------------------------------------------

def _connected(built: _Built, connections: dict[str, Any]) -> tuple[list[wires.Edge], dict[str, list[str]]]:
    """(the connections of the file, each once, {a node that is turned off: what it had other connections with, which are left
    out})."""
    found: dict[tuple[str, ...], wires.Edge] = {}
    off: dict[str, list[str]] = defaultdict(list)
    for source, output, target, number in wires.targets(connections):
        if source not in built.nodes or target not in built.nodes:
            continue
        one, other = built.nodes[source], built.nodes[target]
        given, taken = one.output(output), other.input(number)
        if given is None or taken is None:
            continue
        # turned off, a node passes on by its first ones alone; nothing comes to Error, which waits for it to be on
        if one.off and output and given != ERROR:
            off[source].append(other.first.title)
            continue
        if other.off and number:
            off[target].append(one.first.title)
            continue
        for step in one.steps if given == ERROR else one.steps[-1:]:  # each of them may fail, the last one gives its items
            edge = wires.edge_of(step.step["id"], given, other.first.step["id"], taken)
            found[tuple(edge.values())] = edge
        if len(found) > definitions.MAX_EDGES:
            raise wires.too_many()
    return [*found.values()], off


def _edges(built: _Built, connections: dict[str, Any]) -> list[wires.Edge]:
    """The connections between the steps; one no workflow here may have is left out, and the step it led from says so."""
    between = [wires.edge_of(one.step["id"], "main", other.step["id"], "main")
               for node in built.nodes.values() for one, other in zip(node.steps, node.steps[1:])]
    connected, off = _connected(built, connections)
    steps = {one.step["id"]: one for one in built.steps()}
    of_node = {one.step["id"]: node for node in built.nodes.values() for one in node.steps}
    edges, again = [*between, *connected], True
    while again:  # what stood behind a loop that is none here may have been the way back of another
        edges, left_out = wires.allowed([*steps], edges, after.loops_in(steps))
        for edge in left_out:
            of_node[edge["from"]].around.say(wires.LEFT_OUT, step=steps[edge["to"]].step["name"])
        edges, again = rounds.first_batches(steps, edges)
    for name, others in off.items():
        built.nodes[name].around.say(OFF_ONE_WAY, steps=listed(others))
    rounds.say_ways_out(steps, edges)
    rounds.say_ran_each(steps, edges)
    return edges


def _left_to_the_person(built: _Built, edges: list[wires.Edge], unpaired: dict[str, list[str]]) -> list[wires.Edge]:
    """What only shows once the data are read where they are here: a step that pairs its inputs by fields the two hold in
    different places, and a text that got too long by the names here. They become placeholders, which have one input and one
    output."""
    stands_for: dict[str, str] = {}  # the steps of such a node -> the one that is left of it
    for node in built.nodes.values():
        ids = [one.step["id"] for one in node.steps]
        if fields := unpaired.get(ids[0]):
            node.becomes_placeholder(NOT_PAIRED, fields=", ".join(fields))
        elif not node.placeholder and (problem := node.problem()):
            node.becomes_placeholder(NOT_FITTING, problem=_sentence(problem.message, **problem.values))
        else:
            continue
        stands_for |= dict.fromkeys(ids, ids[0])
    made = []
    for edge in edges:
        source, target = (stands_for.get(edge[end]) for end in ("from", "to"))
        if source is None or source != target:  # not between two steps of one node
            made.append({"from": source or edge["from"], "output": "main" if source else edge["output"],
                         "to": target or edge["to"], "input": "main" if target else edge["input"]})
    return wires.unique(made)


def _own_paths(built: _Built) -> None:
    """Two starts of one kind have a path each: n8n tells them apart by the method too, and a form's is made of its title."""
    taken: dict[str, set[str]] = defaultdict(set)  # by the kind
    for node in built.nodes.values():
        step = node.first.step
        path = step["params"].get("path") if step["type"] in PATH_KINDS else None
        if not path:
            continue
        others = taken[PATH_KINDS[step["type"]]]
        new = free_path(path, others, MAX_WEBHOOK_PATH)
        others.add(folded_path(new))
        if new != path:
            step["params"]["path"] = new
            node.around.say(OTHER_PATH, new=new, path=path)


def _zone_of(data: dict[str, Any]) -> str | None:
    """The time zone of the workflow there, when the file says one."""
    zone = as_dict(data.get("settings")).get("timezone")
    return zone if isinstance(zone, str) and zone in available_timezones() else None


def _say_other_zone(built: _Built, theirs: str, ours: str) -> None:
    for node in built.nodes.values():
        step = node.first.step
        if step["type"] == "scheduleTrigger" and step["params"]["mode"] != "every":
            node.around.say(OTHER_ZONE, theirs=theirs, ours=ours)


def _of_the_whole(settings: dict[str, Any]) -> str:
    """What is said of the settings of the whole workflow there."""
    if not (lost := {name: settings[name] for name in OF_THE_WORKFLOW if settings.get(name)}):
        return ""
    # which workflow it was is a number of that n8n
    said = [name if name == "errorWorkflow" else f"{name}: {value}" for name, value in lost.items()]
    return _sentence(WORKFLOW_SETTINGS, settings=listed(said))


def _say_where_they_led(built: _Built, connections: dict[str, Any]) -> None:
    """Which output of a placeholder led where, when it had more than one or something came to another input: here it has one of
    each."""
    out: dict[str, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    into: dict[str, list[str]] = defaultdict(list)
    for source, output, target, number in wires.targets(connections):
        if source in built.nodes and target in built.nodes:
            out[source][output].append(built.nodes[target].first.title)
            if number:
                into[target].append(f"{built.nodes[source].first.title} → {number + 1}")
    for name, node in built.nodes.items():
        ways = [*into[name]]
        if out[name].keys() - {0}:  # not by its first output alone
            ways += [f"{output + 1} → {listed(targets)}" for output, targets in sorted(out[name].items())]
        if node.placeholder and ways:
            node.around.say(LED, ways="; ".join(ways))


def _notes(built: _Built, stickies: Iterable[dict[str, Any]], whole: str) -> list[dict[str, Any]]:
    """What is said of each node over its step, before anything a person wrote: the node's own note under it, and the free
    ones. When there are more than a workflow has, the last one says of what."""
    left, top = (min((one.step["position"][axis] for one in built.steps()), default=0) for axis in (0, 1))
    written: list[tuple[Any, str, dict[str, Any]]] = [(whole, "", {"position": [left, top - 220]})]  # text, the step it warns of, place
    written += [(node.note(), node.first.title, {"step": node.first.step["id"], "side": "top"}) for node in built.nodes.values()]
    written += [(node.given.get("notes"), "", {"step": node.first.step["id"], "side": "bottom"}) for node in built.nodes.values()]
    written += [(as_dict(sticky.get("parameters")).get("content"), "", {"position": _position(sticky)}) for sticky in stickies]
    found = [(text, title, place) for given, title, place in written
             if isinstance(given, str) and (text := readable(given)[:MAX_NOTE_TEXT].strip())]
    if len(found) > MAX_NOTES:
        more = found[MAX_NOTES - 1:]
        text = _sentence(MORE_NOTES, most=MAX_NOTES, count=len(more), steps=listed(title for _text, title, _place in more if title) or "–")
        found[MAX_NOTES - 1:] = [(text[:MAX_NOTE_TEXT], "", {"position": [left, top - 440]})]
    return [{"id": f"note{number}", "text": text, **place} for number, (text, _title, place) in enumerate(found, start=1)]


def convert(data: dict[str, Any], zone: str = "UTC") -> tuple[str, dict[str, Any]]:
    """(the name, the definition) of n8n's file (see the module); Invalid when it is none Flowyard can read. `zone`: the
    instance's."""
    given = [node for node in data["nodes"] if node["type"] != STICKY]
    if len(given) > definitions.MAX_STEPS or len(data["nodes"]) > definitions.MAX_STEPS + MAX_NOTES:
        raise wires.too_many()
    if definitions.too_deep(data, MAX_DEPTH):
        raise Invalid([FieldProblem("file", NOT_ONE)])
    theirs = _zone_of(data)
    built = _Built(theirs or zone)
    for node in given:
        built.add(node)
    edges = _edges(built, data["connections"])
    last = {name: node.steps[-1].step["id"] for name, node in built.nodes.items()}
    edges = _left_to_the_person(built, edges, after.adjust(built.steps(), edges, last))
    _say_where_they_led(built, data["connections"])
    _own_paths(built)
    if theirs and theirs != zone:
        _say_other_zone(built, theirs, zone)
    notes = _notes(built, [node for node in data["nodes"] if node["type"] == STICKY], _of_the_whole(as_dict(data.get("settings"))))
    name = on_one_line(data["name"]).strip() if isinstance(data.get("name"), str) else ""
    return name[:MAX_NAME].strip() or _sentence(IMPORTED), {
        "engine_version": 1, "nodes": [one.step for one in built.steps()], "edges": edges, "settings": {}, "notes": notes}
