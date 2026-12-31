# SPDX-License-Identifier: AGPL-3.0-or-later
"""The checks of a workflow's definition (design 0.1, 6.4; design of the editor, E4).

check(definition, full=...) answers (errors, warnings), each a list of Problem (the step's id or
None, the parameter or None, the message's translation key). The structure is always checked: a
definition at all, known steps, unique ids and names, connections from an existing step's output
to an existing step's input, no cycle but through the way back of a loop (plan 20: engine/loops.py). The full check of
Save to production also wants a trigger and every required value; for Save to UAT those are warnings (M22: UAT may hold an
unfinished workflow). What a workflow may do and most likely should not is a warning in both: an expression that reads a
step nobody has."""
from __future__ import annotations

import dataclasses
import re
import time
from datetime import UTC, datetime
from typing import Any

from . import cron, form_fields, nodes, param_rows, step_names, step_versions, webhook_auth
from .engine import is_off, loops, notes, packages, pause, settings_of
from .i18n_keys import N_
from .models.workflows import PATH_KINDS
from .nodes import code
from .nodes.services import ai, akamai, approval
from .runs import form_checks
from .variables import NAME
from .whole_numbers import is_number

NOT_A_DEFINITION = N_("This is no workflow definition.")
TOO_MANY = N_("A workflow has at most {steps} steps and {edges} connections.")
NO_DEFINITION = (NOT_A_DEFINITION, TOO_MANY)  # nothing in it is looked at
TRIGGER_NOT_OFF = N_("A start step is not turned off: turn the workflow off, or remove the step.")
UNKNOWN_STEP = N_("This step is unknown.")
DUPLICATE_ID = N_("Two steps have the same id.")
DUPLICATE_NAME = N_("Another step has this name.")
DUPLICATE_CONNECTION = N_("The same connection is there twice.")
EDGE_TO_NOTHING = N_("A connection leads to a step that does not exist.")
UNKNOWN_OUTPUT = N_("This step has no such output.")
NO_SUCH_NAME = N_("This reads the step “{name}”, which the workflow does not have: it gets nothing.")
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
BAD_VALUE = N_("This value does not fit here.")
TOO_LONG = N_("At most {count} characters.")
BAD_PATH = N_("A path has at most 200 letters, digits and the characters - _ . ~ /.")
BAD_SETTINGS = N_("A step's settings are no object.")
MISSING_ERROR_STEP = N_("The chosen step On error is not in the workflow.")
NO_RESPOND_STEP = N_("The answer waits for Respond to webhook, but no such step follows this one.")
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
RETRY_ATTEMPTS = (0, 5)
RETRY_WAIT_SECONDS = (1, 60)


@dataclasses.dataclass(frozen=True)
class Problem:
    node_id: str | None
    field: str | None
    message: str
    values: dict[str, Any] = dataclasses.field(default_factory=dict)  # the message's {placeholders}


def too_deep(value: Any, limit: int) -> bool:
    """Whether the value nests deeper than `limit`, looked at without recursion."""
    waiting = [(value, 1)]
    while waiting:
        found, level = waiting.pop()
        if level > limit:
            return True
        if isinstance(found, dict):
            waiting.extend((one, level + 1) for one in found.values())
        elif isinstance(found, list):
            waiting.extend((one, level + 1) for one in found)
    return False


def is_a_flow(definition: Any) -> bool:
    """Whether it has the shape of a definition, finished or not: steps with an id, a name and a type, and connections."""
    if not isinstance(definition, dict) or too_deep(definition, MAX_DEPTH):
        return False
    found_nodes, found_edges = definition.get("nodes"), definition.get("edges")
    if not isinstance(found_nodes, list) or not isinstance(found_edges, list):
        return False
    return all(isinstance(node, dict) and all(isinstance(node.get(key), str) for key in ("id", "name", "type"))
               and isinstance(node.get("params", {}), dict) and isinstance(node.get("credentials") or {}, dict)
               for node in found_nodes) \
        and all(isinstance(edge, dict) and all(isinstance(edge.get(key), str) for key in ("from", "to", "output", "input"))
                and isinstance(edge.get("disabled", False), bool)  # a connection turned off (editor, E7)
                for edge in found_edges)


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip()) or value == []


def _rows_fit(value: Any, keys: tuple[str, ...], choices: list[str] | None = None) -> bool:
    return isinstance(value, list) and len(value) <= MAX_ROWS and all(
        isinstance(row, dict) and set(row) == set(keys) and all(isinstance(row[key], str) and len(row[key]) <= MAX_TEXT
                                                                for key in keys)
        and (choices is None or row.get("operator") in choices) for row in value)


def _conditions_fit(value: Any, choices: list[str]) -> bool:
    """Rows {left, operator, right}, and the group of one that is not of the first (plan 94)."""
    if not isinstance(value, list) or not all(isinstance(row, dict) and _whole(row.get("group", 1), (1, MAX_ROWS)) for row in value):
        return False
    return _rows_fit([{name: one for name, one in row.items() if name != "group"} for row in value], ("left", "operator", "right"), choices)


def _is_worked_out(step: type[nodes.NodeType], param: dict[str, Any], value: Any) -> bool:
    """Whether a number's setting holds one expression (plan 96); what that gives, the run says."""
    return step.works_out(param) and isinstance(value, str) and len(value) <= MAX_TEXT and step_names.is_expression(value)


def _misfit(step: type[nodes.NodeType], param: dict[str, Any], value: Any) -> tuple[str, dict[str, Any]] | None:
    """Why a value does not fit its parameter, None when it does: the sentence and its values."""
    if _fits(param, value) or _is_worked_out(step, param, value):
        return None
    if param["kind"] == "form_fields":
        return form_fields.misfit(value) or (BAD_VALUE, {})
    longest = param.get("max", MAX_TEXT)
    if param["kind"] == "text" and isinstance(value, str) and len(value) > longest:
        return TOO_LONG, {"count": longest}
    return BAD_VALUE, {}


def _fits(param: dict[str, Any], value: Any) -> bool:
    """Whether a value is one of the parameter's kind (nodes/base.py KINDS); empty counts (REQUIRED
    says whether it may be)."""
    kind = param["kind"]
    if value is None:
        return kind not in ("switch",)
    if kind == "text":  # a param may say its own most ("max": the step Code's area; review of plan 37, I6)
        return isinstance(value, str) and len(value) <= param.get("max", MAX_TEXT)
    if kind == "number":
        return is_number(value)
    if kind == "switch":
        return isinstance(value, bool)
    if kind == "choice":
        return value in param.get("choices", ())
    if kind == "pairs":
        return _rows_fit(value, ("name", "value"))
    if kind == "rows":  # plan 66: Sort's order, Summarize's sums, Switch's cases, the SQL steps' parameters
        return param_rows.fit(param, value, MAX_ROWS, MAX_TEXT)
    if kind == "conditions":
        return _conditions_fit(value, list(param.get("choices", ())))
    if kind == "json":
        return not too_deep(value, MAX_JSON_DEPTH)
    if kind == "form_fields":  # plan 29
        return form_fields.fit(value)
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


def _whole(value: Any, allowed: tuple[int, int]) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and allowed[0] <= value <= allowed[1]


def _settings_shape(node: dict[str, Any]) -> list[Problem]:
    """How a step handles a failed item and whether it is turned off (design of runs, B2)."""
    settings = node.get("settings", {})
    if not isinstance(settings, dict):
        return [Problem(node["id"], None, BAD_SETTINGS)]
    problems = []
    if "on_error" in settings and settings["on_error"] not in nodes.base.ON_ERROR:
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


def of_step(node: dict[str, Any]) -> list[Problem]:
    """What a save anywhere would refuse of one step by itself: its place, id, name, version and the values of its settings."""
    problems = []
    position = node.get("position")
    if not (isinstance(position, list) and len(position) == 2 and all(is_number(value) for value in position)):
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
        if name not in known:
            problems.append(Problem(node["id"], name, UNKNOWN_PARAM))
        elif (wrong := _misfit(step, known[name], value)) is not None:
            problems.append(Problem(node["id"], name, *wrong))
        elif node["type"] in PATH_KINDS and name == "path" and value and value.strip() and not PATH.fullmatch(value.strip()):
            problems.append(Problem(node["id"], name, BAD_PATH))
        elif node["type"] == "formTrigger" and name == "path" and isinstance(value, str) \
                and "sent" in value.strip().strip("/").lower().split("/"):  # review of plan 29, 7
            problems.append(Problem(node["id"], name, SENT_IN_PATH))
    params = step.merged_params(node.get("params", {}))
    if node["type"] == "scheduleTrigger":
        problems += _schedule_shape(node["id"], params)
    if node["type"] == "emailTrigger":
        problems += _mail_shape(node["id"], params)
    if node["type"] == "discordTrigger":  # how often in its range, a channel's ID its number (plan 36)
        every = params.get("every")
        if not (is_number(every) and 5 <= every <= 300):
            problems.append(Problem(node["id"], "every", DISCORD_EVERY))
        channel = str(params.get("channel") or "").strip()
        if channel and not channel.isdigit():
            problems.append(Problem(node["id"], "channel", DISCORD_CHANNEL))
    if node["type"] in pause.WAITS:  # validity and reminder in their ranges (plans 35, 49); its people: _completeness
        problems += [Problem(node["id"], *one) for one in approval.problems(params) if one[0] != "approvers"]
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
        if not (is_number(every) and 1 <= every <= high):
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
    if not (is_number(every) and 1 <= every <= 1440):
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
        settings = settings_of(node)
        if "on_failure" not in settings:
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
        problems += of_step(node)
    links = []
    loop_ids = loops.loop_ids(definition)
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
        if source_type is not None and edge["output"] not in source_type.outputs_with(source):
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
    waits = {node["id"] for node in definition["nodes"] if node["type"] in pause.WAITS}
    bodies = {loop_id: loops.body(loop_id, edges) for loop_id in sorted(loop_ids)}
    for loop_id, inside in bodies.items():
        into, back = loops.strays(loop_id, definition["edges"], bodies)
        if back:
            problems.append(Problem(loop_id, None, BACK_FROM_OUTSIDE))
        problems += [Problem(step, None, pause.IN_A_LOOP) for step in sorted(inside & waits)]  # no pause in a batch (35)
        problems += [Problem(step, None, BODY_FROM_OUTSIDE) for step in sorted({edge["to"] for edge in into})]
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


def _credentials_unfinished(node: dict[str, Any], step: type[nodes.NodeType], params: dict[str, Any]) -> list[Problem]:
    """A credential the step needs and has not (plan 57): its slot shown and not optional."""
    chosen = node.get("credentials") or {}
    return [Problem(node["id"], slot["name"], nodes.base.NO_CREDENTIAL) for slot in step.credential_slots
            if not slot.get("optional") and (step.type, slot["name"]) not in OWN_CREDENTIAL_CHECKS
            and _shown(step, params, slot.get("shown_when") or {}) and not chosen.get(slot["name"])]


def _completeness(definition: dict[str, Any], full: bool) -> list[Problem]:
    problems: list[Problem] = []
    known = [(node, step, step.merged_params(node.get("params", {}))) for node in definition["nodes"]
             if (step := nodes.REGISTRY.get(node["type"])) is not None]
    on = [one for one in known if not is_off(one[0])]  # a step turned off needs none of its values (review of 4. 12., M7)
    if not any(step.is_trigger() for _node, step, _params in known):
        problems.append(Problem(None, None, NO_TRIGGER))
    for node, step, params in on:
        problems += [Problem(node["id"], param["name"], REQUIRED) for param in step.params if param.get("required")
                     and _shown(step, params, param.get("shown_when") or {})
                     and param_rows.missing(step, param["name"], node.get("params", {}), _empty)]
        problems += _credentials_unfinished(node, step, params)
    for node, step, params in known:  # a form's fields (plans 29, 49)
        if step.type == "formTrigger" or (step.type == "formWait" and not is_off(node)):
            problems += [Problem(node["id"], "fields", *one) for one in form_fields.unfinished(params.get("fields"))]
        if step.type == "formTrigger" and params.get("captcha") == "turnstile" and not is_off(node):  # its keys (plan 44)
            if _empty(params.get("turnstile_site_key")):
                problems.append(Problem(node["id"], "turnstile_site_key", form_checks.NO_SITE_KEY))
            if not (node.get("credentials") or {}).get("turnstile"):
                problems.append(Problem(node["id"], "turnstile", form_checks.NO_SECRET))
    for node, step, params in known:  # the step Email received: its mailbox, and where Move goes (plan 23)
        if step.type == "emailTrigger":
            if not (node.get("credentials") or {}).get("mailbox"):
                problems.append(Problem(node["id"], "mailbox", NO_MAILBOX))
            if params.get("after") == "move" and _empty(params.get("move_to")):
                problems.append(Problem(node["id"], "move_to", REQUIRED))
    for node, step, _params in on:  # a webhook's caller: Basic or Signature needs its credential (plan 40)
        if step.type == "webhookTrigger":
            problems += [Problem(node["id"], *one) for one in webhook_auth.unfinished(node)]
    problems += [Problem(step, None, sentence) for step, sentence in packages.unreached(definition)]  # plan 38
    until = time.monotonic() + code.CHECKS_SECONDS
    for node, step, params in on:  # Code: its limits (plan 37)
        if step.type == "code":
            problems += [Problem(node["id"], *one) for one in code.problems(params, compiled=full, until=until)]
    for node, step, params in on:  # Akamai: what its action needs (plan 37)
        if step.type == "akamai":
            problems += [Problem(node["id"], *one) for one in akamai.problems(params)]
    for node, step, params in on:  # Approval for signed-in people names them (plan 35)
        if step.type in pause.WAITS:
            problems += [Problem(node["id"], *one) for one in approval.problems(params) if one[0] == "approvers"]
    # A Webhook whose answer waits for Respond to webhook needs one after it (review of plan 18, M11).
    by_id = {node["id"]: node for node in definition["nodes"]}
    live = [edge for edge in definition["edges"] if not edge.get("disabled")]
    for node, step, params in known:
        if step.type == "webhookTrigger" and params.get("respond") == "respond_step":
            reached = loops.reached([node["id"]], live)
            if not any((by_id.get(found) or {}).get("type") == "respondToWebhook" and not is_off(by_id[found])
                       for found in reached):  # a turned-off one answers nothing
                problems.append(Problem(node["id"], "respond", NO_RESPOND_STEP))
    return problems


def _names_of_nobody(definition: dict[str, Any]) -> list[Problem]:
    """The expressions that read a step by a name none has, one renamed or removed: they give nothing, and the run goes on
    with it (audit of 24. 12. 2026: a call went to another address)."""
    names = {node["name"] for node in definition["nodes"]}
    problems = []
    for node in definition["nodes"]:
        for field, value in (node.get("params") or {}).items():
            read = step_names.read_by(value, code=node["type"] == "code" and field == "code")
            problems += [Problem(node["id"], field, NO_SUCH_NAME, {"name": name}) for name in sorted(read - names)]
    return problems


def check(definition: Any, *, full: bool) -> tuple[list[Problem], list[Problem]]:
    """(errors, warnings) of a definition; `full`: the check of Save to production. Steps of an older version are
    checked as they are converted (plan 66: every way in converts them; step_versions.py)."""
    definition = step_versions.upgrade(definition)
    if not is_a_flow(definition):
        return [Problem(None, None, NOT_A_DEFINITION)], []
    if len(definition["nodes"]) > MAX_STEPS or len(definition["edges"]) > MAX_EDGES:
        return [Problem(None, None, TOO_MANY, {"steps": MAX_STEPS, "edges": MAX_EDGES})], []
    errors = _structure(definition)
    unfinished, odd = _completeness(definition, full), _names_of_nobody(definition)
    return (errors + unfinished, odd) if full else (errors, unfinished + odd)
