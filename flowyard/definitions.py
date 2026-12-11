# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checks of a workflow's definition (design 0.1, 6.4; design of the editor, E4).

check(definition, full=...) answers (errors, warnings), each a list of Problem (the step's id or
None, the parameter or None, the message's translation key). The structure is always checked: a
definition at all, known steps, unique ids and names, connections from an existing step's output
to an existing step's input, no cycle but through the way back of a loop (plan 20: engine/loops.py). The full check of Save to production
also wants a trigger and every required value; for Save to UAT those are warnings (M22: UAT may
hold an unfinished workflow)."""
from __future__ import annotations

import dataclasses
import math
import re
from datetime import UTC, datetime
from typing import Any

from . import cron, form_conditions, nodes, param_rows, step_versions, webhook_auth
from .engine import loops, notes, packages, pause
from .i18n_keys import N_
from .nodes import code, forms
from .nodes.services import ai, akamai, approval
from .runs import form_checks
from .variables import NAME

NOT_A_DEFINITION = N_("This is no workflow definition.")
TRIGGER_NOT_OFF = N_("A start step is not turned off: turn the workflow off, or remove the step.")
UNKNOWN_STEP = N_("This step is unknown.")
DUPLICATE_ID = N_("Two steps have the same id.")
DUPLICATE_NAME = N_("Another step has this name.")
DUPLICATE_CONNECTION = N_("The same connection is there twice.")
EDGE_TO_NOTHING = N_("A connection leads to a step that does not exist.")
UNKNOWN_OUTPUT = N_("This step has no such output.")
NO_CREDENTIAL = N_("Choose a credential.")  # plan 57
# slots whose step says what it misses in its own words (the checks below)
OWN_CREDENTIAL_CHECKS = {("emailTrigger", "mailbox"), ("formTrigger", "turnstile"), ("webhookTrigger", "basic"),
                         ("webhookTrigger", "signature")}
UNKNOWN_INPUT = N_("This step takes no connection.")
CYCLE = N_("The connections go round in a circle.")
BACK_FROM_OUTSIDE = N_("The way back into a loop comes from the steps of its batch.")
BODY_FROM_OUTSIDE = N_("A step of a loop's batch takes connections only from the batch's steps.")
ONE_CALL_TRIGGER = N_("A workflow has one step When a workflow calls.")
NO_TRIGGER = N_("The workflow needs a trigger: a step that starts it.")
REQUIRED = N_("Fill this in.")
BAD_POSITION = N_("This step has no place on the canvas.")
UNKNOWN_VERSION = N_("This version of the step is unknown.")
BAD_NAME = N_("A step's name has 1 to 100 characters.")
BAD_ID = N_("This step's id is not one Flowyard makes.")
UNKNOWN_PARAM = N_("This step has no such setting.")
SHOW_IF_EARLIER = N_("The field {name} is shown by a field before it that has a value.")
BAD_VALUE = N_("This value does not fit here.")
BAD_PATH = N_("A path has at most 200 letters, digits and the characters - _ . ~ /.")
BAD_SETTINGS = N_("A step's settings are no object.")
MISSING_ERROR_STEP = N_("The chosen step On error is not in the workflow.")
NO_RESPOND_STEP = N_("The answer waits for Respond to webhook, but no such step follows this one.")
# A form's fields (plan 29): unfinished in UAT, refused in production, as a Webhook's path
FORM_NEEDS_A_FIELD = N_("A form needs a field.")
CHOICE_NEEDS_OPTIONS = N_("A choice needs its options.")
FIELD_NAMED_TWICE = N_("Two fields are named {name}.")
FIELD_NAME = re.compile(r"[a-z0-9_]{1,64}")
# names a form's send or its item uses itself (review of plan 29, 5)
RESERVED_FIELD_NAMES = frozenset({"csrf_token", "form_step", "submitted_by",
                                  "pow_challenge", "pow_signature", "pow_nonce"})  # the browser's check (plan 44)
SENT_IN_PATH = N_("A form's path cannot hold the part sent: its sends' pages are <path>/sent/….")
BAD_EVERY = N_("Every 1 to 1440 minutes, or 1 to 168 hours.")
BAD_MAIL_EVERY = N_("Every 1 to 1440 minutes.")
BAD_FOLDER = N_("A folder's name is one line.")
NO_MAILBOX = N_("Choose the mailbox's credential.")
MOVE_TO_ITSELF = N_("Move to another folder than the one it looks at.")
BAD_TIME = N_("A time as HH:MM, from 00:00 to 23:59.")
DISCORD_EVERY = N_("5 to 300 seconds.")
DISCORD_CHANNEL = N_("A channel's ID is its number.")
BAD_DAYS = N_("Days as mon, tue, wed, thu, fri, sat, sun, separated by commas.")
TIME = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")

MAX_STEPS = 500
MAX_EDGES = 2000
MAX_NAME = 100
MAX_ID = 64
MAX_TEXT = 10000
MAX_ROWS = 200
MAX_DEPTH = 40  # of the whole definition: deeper is no definition (its reads would fail)
MAX_JSON_DEPTH = 20  # of a JSON parameter
PATH = re.compile(r"[A-Za-z0-9._~/-]{1,200}")
PERSON = re.compile(r"(user|group)-[1-9][0-9]{0,18}")  # a user or group chosen in a step (plan 35)
ON_ERROR = ("stop", "continue", "error_output")  # design of runs, B2 (M14 of design 0.1)
RETRY_ATTEMPTS = (0, 5)
RETRY_WAIT_SECONDS = (1, 60)


@dataclasses.dataclass(frozen=True)
class Problem:
    node_id: str | None
    field: str | None
    message: str
    values: dict[str, Any] = dataclasses.field(default_factory=dict)  # the message's {placeholders}


def _depth(value: Any, limit: int) -> int:
    """How deep the value nests, counted up to `limit` + 1 (no deeper look, no recursion error)."""
    stack, deepest = [(value, 1)], 0
    while stack:
        current, depth = stack.pop()
        deepest = max(deepest, depth)
        if deepest > limit:
            return deepest
        if isinstance(current, dict):
            children = current.values()
        elif isinstance(current, list):
            children = current
        else:
            children = ()
        stack.extend((child, depth + 1) for child in children)
    return deepest


def _shape_is_right(definition: Any) -> bool:
    if not isinstance(definition, dict) or _depth(definition, MAX_DEPTH) > MAX_DEPTH:
        return False
    found_nodes, found_edges = definition.get("nodes"), definition.get("edges")
    if not isinstance(found_nodes, list) or not isinstance(found_edges, list):
        return False
    return all(isinstance(node, dict) and all(isinstance(node.get(key), str) for key in ("id", "name", "type"))
               and isinstance(node.get("params", {}), dict) for node in found_nodes) \
        and len(found_nodes) <= MAX_STEPS and len(found_edges) <= MAX_EDGES \
        and all(isinstance(edge, dict) and all(isinstance(edge.get(key), str) for key in ("from", "to", "output", "input"))
                and isinstance(edge.get("disabled", False), bool)  # a connection turned off (editor, E7)
                for edge in found_edges)


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == []


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _rows_fit(value: Any, keys: tuple[str, ...], choices: list[str] | None = None) -> bool:
    return isinstance(value, list) and len(value) <= MAX_ROWS and all(
        isinstance(row, dict) and set(row) == set(keys) and all(isinstance(row[key], str) and len(row[key]) <= MAX_TEXT
                                                                for key in keys)
        and (choices is None or row.get("operator") in choices) for row in value)


def _fits(param: dict[str, Any], value: Any) -> bool:
    """Whether a value is one of the parameter's kind (nodes/base.py KINDS); empty counts (REQUIRED
    says whether it may be)."""
    kind = param["kind"]
    if value is None:
        return kind not in ("switch",)
    if kind == "text":  # a param may say its own most ("max": the step Code's area; review of plan 37, I6)
        return isinstance(value, str) and len(value) <= param.get("max", MAX_TEXT)
    if kind == "number":
        return _number(value)
    if kind == "switch":
        return isinstance(value, bool)
    if kind == "choice":
        return value in param.get("choices", ())
    if kind == "pairs":
        return _rows_fit(value, ("name", "value"))
    if kind == "rows":  # plan 66: Sort's order, Summarize's sums, Switch's cases, the SQL steps' parameters
        return param_rows.fit(param, value, MAX_ROWS, MAX_TEXT)
    if kind == "conditions":
        return _rows_fit(value, ("left", "operator", "right"), list(param.get("choices", ())))
    if kind == "json":
        return _depth(value, MAX_JSON_DEPTH) <= MAX_JSON_DEPTH
    if kind == "form_fields":  # plan 29
        return _form_fields_fit(value)
    if kind == "data_fields":  # the shape of an AI's data (plan 32)
        return ai.fields_fit(value)
    if kind == "choices":  # a text "mon, wed" (3. 12.); which of them is a step's own check (a typed day is told there)
        return isinstance(value, str) and len(value) <= MAX_TEXT
    if kind == "workflow":  # its id (plan 20)
        return _whole(value, (1, 2**63 - 1))
    if kind == "package":  # a package's id (plan 38)
        return isinstance(value, str) and len(value) <= packages.MAX_ID
    if kind == "variables":  # names of the project's variables (plan 36)
        return isinstance(value, list) and len(value) <= 200 and all(isinstance(one, str) and NAME.fullmatch(one)
                                                                       for one in value)
    if kind == "variable":  # one name, or an expression giving it (plan 36)
        return isinstance(value, str) and len(value) <= MAX_TEXT
    if kind == "people":  # users and groups of the instance (plan 35: Approval)
        return isinstance(value, list) and len(value) <= 100 and all(isinstance(one, str) and PERSON.fullmatch(one)
                                                                       for one in value)
    return False


def _form_fields_fit(value: Any) -> bool:
    """A form's fields as the editor writes them, within the limits of a form (plan 29)."""
    def text(found: Any, longest: int) -> bool:
        return isinstance(found, str) and len(found) <= longest and found.isprintable()

    def condition(found: Any) -> bool:  # plan 44: shown by an earlier field's value; plan 76: by a condition
        return isinstance(found, dict) and set(found) - {"operator"} == {"field", "is"} \
            and found.get("operator", "equals") in form_conditions.FORM_CONDITIONS and isinstance(found["field"], str) \
            and FIELD_NAME.fullmatch(found["field"]) is not None and text(found["is"], forms.MAX_LABEL)

    return isinstance(value, list) and len(value) <= forms.MAX_FIELDS and all(
        isinstance(field, dict) and set(field) - {"show_if"} == {"kind", "label", "name", "required", "hint", "options"}
        and ("show_if" not in field or condition(field["show_if"]))
        and field["kind"] in forms.FIELD_KINDS and text(field["label"], forms.MAX_LABEL)
        and isinstance(field["name"], str) and FIELD_NAME.fullmatch(field["name"]) is not None
        and field["name"] not in RESERVED_FIELD_NAMES
        and isinstance(field["required"], bool) and text(field["hint"], forms.MAX_HINT)
        and isinstance(field["options"], list) and len(field["options"]) <= forms.MAX_OPTIONS
        and all(text(option, forms.MAX_LABEL) for option in field["options"]) for field in value)


def _form_unfinished(node_id: str, fields: Any) -> list[Problem]:
    """What a form still lacks (plan 29): a field, a choice's options, a name of its own for each field."""
    if not isinstance(fields, list) or not fields:
        return [Problem(node_id, "fields", FORM_NEEDS_A_FIELD)]
    problems = [Problem(node_id, "fields", CHOICE_NEEDS_OPTIONS) for field in fields
                if isinstance(field, dict) and field.get("kind") == "choice" and not field.get("options")][:1]
    names = [field.get("name") for field in fields if isinstance(field, dict)]
    twice = sorted({name for name in names if names.count(name) > 1 and isinstance(name, str)})
    problems += [Problem(node_id, "fields", FIELD_NAMED_TWICE, {"name": name}) for name in twice]
    earlier: dict[str, str] = {}  # a condition names an earlier field that has a value (plan 44)
    for one in fields:
        if not isinstance(one, dict):
            continue
        shown_if = one.get("show_if")
        if isinstance(shown_if, dict) and earlier.get(shown_if.get("field"), "page") in forms.NO_VALUE_KINDS:
            problems.append(Problem(node_id, "fields", SHOW_IF_EARLIER, {"name": str(one.get("name"))}))
        if isinstance(one.get("name"), str):
            earlier[one["name"]] = str(one.get("kind"))
    return problems


def _whole(value: Any, allowed: tuple[int, int]) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and allowed[0] <= value <= allowed[1]


def _settings_shape(node: dict[str, Any]) -> list[Problem]:
    """How a step handles a failed item and whether it is turned off (design of runs, B2)."""
    settings = node.get("settings", {})
    if not isinstance(settings, dict):
        return [Problem(node["id"], None, BAD_SETTINGS)]
    problems = []
    if "on_error" in settings and settings["on_error"] not in ON_ERROR:
        problems.append(Problem(node["id"], "on_error", BAD_VALUE))
    retry = settings.get("retry")
    if "retry" in settings and not (isinstance(retry, dict) and _whole(retry.get("max", 0), RETRY_ATTEMPTS)
                                    and _whole(retry.get("wait_seconds", 1), RETRY_WAIT_SECONDS)):
        problems.append(Problem(node["id"], "retry", BAD_VALUE))
    if not isinstance(settings.get("disabled", False), bool):
        problems.append(Problem(node["id"], "disabled", BAD_VALUE))
    elif settings.get("disabled") and node.get("type") in nodes.REGISTRY \
            and nodes.REGISTRY[node["type"]].is_trigger():  # it would only look off (review of 4. 12., C1)
        problems.append(Problem(node["id"], "disabled", TRIGGER_NOT_OFF))
    return problems


def _off(node: dict[str, Any]) -> bool:
    """A step turned off (the owner, 4. 12.): a run passes its items on without running it."""
    settings = node.get("settings")
    return isinstance(settings, dict) and settings.get("disabled") is True


def _node_shape(node: dict[str, Any]) -> list[Problem]:
    """The shape of one step: its place, id, name, version and the values of its settings."""
    problems = []
    position = node.get("position")
    if not (isinstance(position, list) and len(position) == 2 and all(_number(value) for value in position)):
        problems.append(Problem(node["id"], None, BAD_POSITION))
    if not 0 < len(node["id"]) <= MAX_ID:
        problems.append(Problem(node["id"], None, BAD_ID))
    if not 0 < len(node["name"].strip()) <= MAX_NAME or not node["name"].isprintable():
        problems.append(Problem(node["id"], "name", BAD_NAME))
    problems += _settings_shape(node)
    step = nodes.REGISTRY.get(node["type"])
    if step is None:
        return problems
    if node.get("type_version", 1) != step.type_version:  # the step's own (plan 66: 2 for the steps with rows)
        problems.append(Problem(node["id"], None, UNKNOWN_VERSION))
    known = {param["name"]: param for param in step.params}
    for name, value in node.get("params", {}).items():
        if name not in known:  # a setting a step had once is still read as it was (plan 40: require_token)
            if not (name in step.former_params and isinstance(value, step.former_params[name])):
                problems.append(Problem(node["id"], name, UNKNOWN_PARAM))
        elif not _fits(known[name], value):
            problems.append(Problem(node["id"], name, BAD_VALUE))
        elif node["type"] in ("webhookTrigger", "formTrigger", "jiraTrigger") and name == "path" and value \
                and value.strip() \
                and not PATH.fullmatch(value.strip()):
            problems.append(Problem(node["id"], name, BAD_PATH))
        elif node["type"] == "formTrigger" and name == "path" and isinstance(value, str) \
                and "sent" in value.strip().strip("/").lower().split("/"):  # review of plan 29, 7
            problems.append(Problem(node["id"], name, SENT_IN_PATH))
    if node["type"] == "scheduleTrigger":
        problems += _schedule_shape(node["id"], step.merged_params(node.get("params", {})))
    if node["type"] == "emailTrigger":
        problems += _mail_shape(node["id"], step.merged_params(node.get("params", {})))
    if node["type"] == "discordTrigger":  # how often in its range, a channel's ID its number (plan 36)
        params = step.merged_params(node.get("params", {}))
        every = params.get("every")
        if not (_number(every) and 5 <= float(every) <= 300):
            problems.append(Problem(node["id"], "every", DISCORD_EVERY))
        channel = str(params.get("channel") or "").strip()
        if channel and not channel.isdigit():
            problems.append(Problem(node["id"], "channel", DISCORD_CHANNEL))
    if node["type"] in pause.WAITS:  # validity and reminder in their ranges (plans 35, 49); its people: _completeness
        problems += [Problem(node["id"], name, sentence) for name, sentence
                     in approval.problems(step.merged_params(node.get("params", {}))) if name != "approvers"]
    slots = {slot["name"] for slot in step.credential_slots}  # a credential by its id, in a slot of the step
    chosen = node.get("credentials")
    chosen = {} if chosen is None else chosen  # left out or null: none (review of plan 21)
    for name, value in (chosen.items() if isinstance(chosen, dict) else [(None, chosen)]):
        if name not in slots or not (value is None or _whole(value, (1, 2**63 - 1))):
            problems.append(Problem(node["id"], name, BAD_VALUE))
    return problems


def _schedule_shape(node_id: str, params: dict[str, Any]) -> list[Problem]:
    """A schedule's values in their ranges (design of runs, B3): checked for UAT as for production,
    as the scheduler cannot run what it cannot count."""
    problems = []
    if params.get("mode") == "cron":  # whether it ever runs does not depend on the zone (plan 63)
        try:
            cron.next_after(cron.parse(params.get("cron") or ""), datetime.now(UTC), UTC)
        except cron.CronError as error:
            problems.append(Problem(node_id, "cron", error.message, error.values))
    elif params.get("mode") == "every":
        every, high = params.get("every"), 1440 if params.get("unit") != "hours" else 168
        if not (isinstance(every, (int, float)) and not isinstance(every, bool) and 1 <= every <= high):
            problems.append(Problem(node_id, "every", BAD_EVERY))
    else:
        if not (isinstance(params.get("at"), str) and TIME.fullmatch(params["at"].strip())):
            problems.append(Problem(node_id, "at", BAD_TIME))
        if params.get("days") == "custom":
            days = [day.strip().lower() for day in str(params.get("custom_days") or "").split(",") if day.strip()]
            if not days or any(day not in nodes.steps.DAYS for day in days):
                problems.append(Problem(node_id, "custom_days", BAD_DAYS))
    return problems


def _mail_shape(node_id: str, params: dict[str, Any]) -> list[Problem]:
    """How often the step Email received looks, and its folders' names (plan 23): as a schedule's, checked
    for UAT as for production."""
    problems = []
    every = params.get("every")
    if not (isinstance(every, (int, float)) and not isinstance(every, bool) and 1 <= every <= 1440):
        problems.append(Problem(node_id, "every", BAD_MAIL_EVERY))
    for name in ("folder", "move_to"):
        value = params.get(name)
        if isinstance(value, str) and any(ord(sign) < 32 or ord(sign) == 127 for sign in value):
            problems.append(Problem(node_id, name, BAD_FOLDER))

    def same(name: Any) -> str:  # INBOX is INBOX in any case (RFC 3501); other names tell case apart
        name = str(name or "").strip()
        return "INBOX" if name.upper() == "INBOX" else name

    if params.get("after") == "move" and str(params.get("move_to") or "").strip() \
            and same(params.get("move_to")) == same(params.get("folder")):
        problems.append(Problem(node_id, "move_to", MOVE_TO_ITSELF))  # each look would run it again (review, M1)
    return problems


def _whole_id(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _action_shape(action: Any) -> bool:
    """{"run": "step", "node": id} or {"run": "workflow", "workflow": id[, "set_by": id]}."""
    if not isinstance(action, dict):
        return False
    if action.get("run") == "step":
        return set(action) == {"run", "node"} and isinstance(action["node"], str)
    if action.get("run") == "workflow":
        return set(action) <= {"run", "workflow", "set_by"} and _whole_id(action.get("workflow")) \
            and ("set_by" not in action or _whole_id(action["set_by"]))
    return False


def _failure_actions(definition: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[Problem]:
    """Action on failure (settings.on_failure; spec 2026-11-28-flowyard-action-on-failure-design.md):
    only on a start step that is not On error, of a known shape; a step of this workflow must be a
    step On error of the definition. Who chose a workflow is the save's (runs/failure_actions.py)."""
    problems = []
    for node in definition["nodes"]:
        settings = node.get("settings")
        if not isinstance(settings, dict) or "on_failure" not in settings:
            continue
        step, action = nodes.REGISTRY.get(node["type"]), settings["on_failure"]
        if step is None:
            continue  # UNKNOWN_STEP says it
        if step.group != "trigger" or step.type == "errorTrigger" or not _action_shape(action):
            problems.append(Problem(node["id"], "on_failure", BAD_VALUE))
        elif action["run"] == "step" and (by_id.get(action["node"]) or {}).get("type") != "errorTrigger":
            problems.append(Problem(node["id"], "on_failure", MISSING_ERROR_STEP))
    return problems


def _cycle(edges: list[tuple[str, str]]) -> str | None:
    following: dict[str, list[str]] = {}
    for source, target in edges:
        following.setdefault(source, []).append(target)
    state: dict[str, int] = {}  # 1: on the path, 2: done

    def visit(start: str) -> str | None:
        stack = [(start, iter(following.get(start, ())))]
        state[start] = 1
        while stack:
            current, rest = stack[-1]
            step = next(rest, None)
            if step is None:
                state[current] = 2
                stack.pop()
            elif state.get(step) == 1:
                return step  # a step on the circle
            elif step not in state:
                state[step] = 1
                stack.append((step, iter(following.get(step, ()))))
        return None

    for node in list(following):
        if node not in state:
            found = visit(node)
            if found is not None:
                return found
    return None


def _structure(definition: dict[str, Any]) -> list[Problem]:
    problems: list[Problem] = [Problem(step, field, sentence)
                               for step, field, sentence in [*packages.check(definition), *notes.check(definition)]]
    by_id: dict[str, dict[str, Any]] = {}
    names: set[str] = set()
    for node in definition["nodes"]:
        if node["id"] in by_id:
            problems.append(Problem(node["id"], None, DUPLICATE_ID))
        by_id.setdefault(node["id"], node)
        # Lower case, as the editor's toLowerCase(): one rule on both sides (review of plan 09, M6).
        if node["name"].strip().lower() in names:
            problems.append(Problem(node["id"], "name", DUPLICATE_NAME))
        names.add(node["name"].strip().lower())
        if node["type"] not in nodes.REGISTRY:
            problems.append(Problem(node["id"], None, UNKNOWN_STEP))
        problems += _node_shape(node)
    links = []
    loop_ids = {node["id"] for node in definition["nodes"] if node["type"] == loops.LOOP}
    keys: set[tuple[str, str, str, str]] = set()
    for edge in definition["edges"]:
        key = (edge["from"], edge["output"], edge["to"], edge["input"])
        if key in keys:  # the editor would turn off or delete only one of the two
            problems.append(Problem(None, None, DUPLICATE_CONNECTION))
        keys.add(key)
        source, target = by_id.get(edge["from"]), by_id.get(edge["to"])
        if source is None or target is None:
            problems.append(Problem(None, None, EDGE_TO_NOTHING))
            continue
        source_type, target_type = nodes.REGISTRY.get(source["type"]), nodes.REGISTRY.get(target["type"])
        if source_type is not None and edge["output"] not in source_type.outputs_of(source.get("params")):
            problems.append(Problem(source["id"], None, UNKNOWN_OUTPUT))
        if target_type is not None and edge["input"] not in target_type.inputs:
            problems.append(Problem(target["id"], None, UNKNOWN_INPUT))
        if not loops.is_back(edge, loop_ids):  # a way back into a loop may close a circle (plan 20)
            links.append((edge["from"], edge["to"]))
    circle = _cycle(links)
    if circle is not None:
        problems.append(Problem(circle, None, CYCLE))
    else:
        problems += _loops(definition, loop_ids)
    called = [node["id"] for node in definition["nodes"] if node["type"] == "calledByWorkflow"]
    problems += [Problem(node_id, None, ONE_CALL_TRIGGER) for node_id in called[1:]]  # plan 20
    return problems + _failure_actions(definition, by_id)


def _loops(definition: dict[str, Any], loop_ids: set[str]) -> list[Problem]:
    """A way back comes from the loop's body; a step of the body takes connections only from the loop's
    batch or the body (no item from outside a batch; plan 20). Run only when no circle is left."""
    problems: list[Problem] = []
    edges = loops.forward(definition)
    by_id = {node["id"]: node for node in definition["nodes"]}
    for loop_id in sorted(loop_ids):
        inside = loops.body(definition, loop_id, edges)
        # a step of a loop inside this one runs for each of its batches: its way back would skip them (I2)
        deeper = {step for other in loop_ids & inside for step in loops.body(definition, other, edges)}
        if any(loops.is_back(edge, {loop_id}) and (edge["from"] not in inside or edge["from"] in deeper)
               for edge in definition["edges"]):
            problems.append(Problem(loop_id, None, BACK_FROM_OUTSIDE))
        for step in sorted(inside):
            if (by_id.get(step) or {}).get("type") in pause.WAITS:  # a run cannot pause inside a batch (plan 35)
                problems.append(Problem(step, None, pause.IN_A_LOOP))
            if any(edge["to"] == step and edge["from"] not in inside
                   and not (edge["from"] == loop_id and edge["output"] == loops.BATCH) for edge in edges):
                problems.append(Problem(step, None, BODY_FROM_OUTSIDE))
    return problems


def _shown(step: type[nodes.NodeType], params: dict[str, Any], when: dict[str, list[str]] | list[Any]) -> bool:
    """Whether a field or slot with this shown_when is shown (as the editor's fields.shown decides); a list of
    conditions: when any holds (plan 70)."""
    if isinstance(when, list):
        return any(_shown(step, params, one) for one in when)
    kinds = {param["name"]: param.get("kind") for param in step.params}
    for name, allowed in when.items():
        value = params.get(name)
        if kinds.get(name) == "choices":  # several ticked (Notify's channels)
            if not {one.strip() for one in str(value or "").split(",")} & set(allowed):
                return False
        elif str(value) not in allowed and value not in allowed:
            return False
    return True


def _credentials_unfinished(node: dict[str, Any], step: type[nodes.NodeType]) -> list[Problem]:
    """A credential the step needs and has not (plan 57): its slot shown and not optional."""
    params, chosen = step.merged_params(node.get("params", {})), node.get("credentials") or {}
    return [Problem(node["id"], slot["name"], NO_CREDENTIAL) for slot in step.credential_slots
            if not slot.get("optional") and (step.type, slot["name"]) not in OWN_CREDENTIAL_CHECKS
            and _shown(step, params, slot.get("shown_when") or {}) and not chosen.get(slot["name"])]


def _completeness(definition: dict[str, Any], full: bool = False) -> list[Problem]:
    problems: list[Problem] = []
    known = [(node, nodes.REGISTRY[node["type"]]) for node in definition["nodes"] if node["type"] in nodes.REGISTRY]
    if not any(step.is_trigger() for _node, step in known):
        problems.append(Problem(None, None, NO_TRIGGER))
    for node, step in known:
        params = node.get("params", {})
        if _off(node):  # a step turned off needs none of its values (review of 4. 12., M7)
            continue
        problems += [Problem(node["id"], name, REQUIRED) for name in step.required()
                     if param_rows.missing(step, name, params, _empty)]
        problems += _credentials_unfinished(node, step)
    for node, step in known:  # a form's fields (plans 29, 49)
        if step.type == "formWait" and not _off(node):
            problems += _form_unfinished(node["id"], step.merged_params(node.get("params", {})).get("fields"))
        if step.type == "formTrigger":
            merged = step.merged_params(node.get("params", {}))
            problems += _form_unfinished(node["id"], merged.get("fields"))
            if merged.get("captcha") == "turnstile" and not _off(node):  # its two keys (plan 44)
                if _empty(merged.get("turnstile_site_key")):
                    problems.append(Problem(node["id"], "turnstile_site_key", form_checks.NO_SITE_KEY))
                if not (node.get("credentials") or {}).get("turnstile"):
                    problems.append(Problem(node["id"], "turnstile", form_checks.NO_SECRET))
    for node, step in known:  # the step Email received: its mailbox, and where Move goes (plan 23)
        if step.type == "emailTrigger":
            params = step.merged_params(node.get("params", {}))
            if not (node.get("credentials") or {}).get("mailbox"):
                problems.append(Problem(node["id"], "mailbox", NO_MAILBOX))
            if params.get("after") == "move" and _empty(params.get("move_to")):
                problems.append(Problem(node["id"], "move_to", REQUIRED))
    for node, step in known:  # a webhook's caller: Basic or Signature needs its credential (plan 40)
        if step.type == "webhookTrigger" and not _off(node):
            problems += [Problem(node["id"], field, sentence) for field, sentence in webhook_auth.unfinished(node)]
    problems += [Problem(step, None, sentence) for step, sentence in packages.unreached(definition)]  # plan 38
    for node, step in known:  # Code: its limits (plan 37)
        if step.type == "code" and not _off(node):
            problems += [Problem(node["id"], name, sentence, values)
                         for name, sentence, values in code.problems(step.merged_params(node.get("params", {})),
                                                                     compiled=full)]
    for node, step in known:  # Akamai: what its action needs (plan 37)
        if step.type == "akamai" and not _off(node):
            problems += [Problem(node["id"], name, sentence)
                         for name, sentence in akamai.problems(step.merged_params(node.get("params", {})))]
    for node, step in known:  # Approval for signed-in people names them (plan 35)
        if step.type in pause.WAITS and not _off(node):
            problems += [Problem(node["id"], name, sentence) for name, sentence
                         in approval.problems(step.merged_params(node.get("params", {}))) if name == "approvers"]
    # A Webhook whose answer waits for Respond to webhook needs one after it (review of plan 18, M11).
    by_id = {node["id"]: node for node in definition["nodes"]}
    for node, step in known:
        if step.type == "webhookTrigger" and (node.get("params") or {}).get("respond") == "respond_step":
            reached, frontier = set(), [node["id"]]
            while frontier:
                current = frontier.pop()
                for edge in definition["edges"]:
                    if edge["from"] == current and edge["to"] not in reached and not edge.get("disabled"):
                        reached.add(edge["to"])
                        frontier.append(edge["to"])
            if not any((by_id.get(found) or {}).get("type") == "respondToWebhook" and not _off(by_id[found])
                       for found in reached):  # a turned-off one answers nothing
                problems.append(Problem(node["id"], "respond", NO_RESPOND_STEP))
    return problems


def check(definition: Any, *, full: bool) -> tuple[list[Problem], list[Problem]]:
    """(errors, warnings) of a definition; `full`: the check of Save to production. Steps of an older version are
    checked as they are converted (plan 66: every way in converts them; step_versions.py)."""
    definition = step_versions.upgrade(definition)
    if not _shape_is_right(definition):
        return [Problem(None, None, NOT_A_DEFINITION)], []
    errors = _structure(definition)
    unfinished = _completeness(definition, full)
    return (errors + unfinished, []) if full else (errors, unfinished)
