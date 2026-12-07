# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read variables and Write variable (plan 36; spec 2026-12-04 chat starts and variables, B): the variables of the
workflow's project (flowyard/variables.py), in the run's environment, through RunContext.variables (the worker's)."""
from __future__ import annotations

from typing import Any

from ..engine import StepFailed
from ..i18n_keys import N_
from .base import NodeType, StepContext

NO_PROJECT = N_("This run has no project's variables.")
NO_NAME = N_("Fill in the variable's name.")
TYPES = {"text": N_("Text"), "number": N_("Number"), "boolean": N_("Yes or no"), "json": N_("JSON")}


def _variables(ctx: StepContext) -> Any:
    work = getattr(ctx.run, "variables", None)
    if work is None:
        raise StepFailed(NO_PROJECT)
    return work


class ReadVariables(NodeType):
    type = "readVariables"
    label = N_("Read variables")
    description = N_("Adds the project's variables to each item, as the run's environment has them.")
    group = "data"
    params = [{"name": "names", "label": N_("Variables"), "kind": "variables", "default": [],
               "hint": N_("None chosen: all of them. Each item gets them under vars.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        names = [one for one in ctx.node.get("params", {}).get("names") or [] if isinstance(one, str)]
        found = _variables(ctx)("read", names)
        return {"main": [{**item, "json": {**item.get("json", {}), "vars": dict(found)}} for item in ctx.items]}


class WriteVariable(NodeType):
    type = "writeVariable"
    label = N_("Write variable")
    description = N_("Writes a variable of the project, in the run's environment only.")
    group = "data"
    params = [{"name": "name", "label": N_("Variable"), "kind": "variable", "default": "", "required": True,
               "hint": N_("One of the project's, or a new name: the step makes it.")},
              {"name": "value", "label": N_("Value"), "kind": "text", "default": "", "required": True,
               "hint": N_("{{ }} takes the run's data of the first item.")},
              {"name": "type", "label": N_("Type of a new one"), "kind": "choice", "choices": list(TYPES),
               "choice_labels": TYPES, "default": "text",
               "hint": N_("An existing variable keeps its own type.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        name = str(ctx.param("name", 0) or "").strip()
        if not name:
            raise StepFailed(NO_NAME)
        stored = _variables(ctx)("write", {"name": name, "value": ctx.param("value", 0),
                                           "type": ctx.node.get("params", {}).get("type") or "text"})
        known = getattr(ctx.run, "shared", {}).get("vars")
        if known is not None:  # `vars` sees the write (plan 39), under the variable's own name
            known[next((one for one in known if one.lower() == name.lower()), name)] = stored
        return {"main": [{**item, "json": {**item.get("json", {}), "variable": {"name": name, "value": stored}}}
                         for item in ctx.items]}


STEPS: tuple[type[NodeType], ...] = (ReadVariables, WriteVariable)
