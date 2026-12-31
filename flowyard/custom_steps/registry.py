# SPDX-License-Identifier: AGPL-3.0-or-later
"""The installed custom steps as step types (plan 59, Task 2): each version a type of its own,
"custom:<id>@<version>", in nodes.REGISTRY beside the built-in steps, so the editor lists it, a definition names it
and the engine runs it. `refresh` puts in what is installed and takes out what was deleted: at the start and after
a change here; `follow` after one of another server on the same database (the beat of the runs, runs/workers.py)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import nodes
from ..i18n_keys import N_
from ..models import CustomStep
from ..nodes.base import NodeType, StepContext
from . import format as step_format

PREFIX = "custom:"
DEFAULTS = {"text": "", "choice": None, "switch": False, "number": None, "json": None, "pairs": []}
OPERATION_LABEL = N_("Operation")
SIGN_IN_LABEL = N_("Sign-in")


def type_of(step_id: str, version: str) -> str:
    return f"{PREFIX}{step_id}@{version}"


class CustomStepType(NodeType):
    """A custom step: its file (`data`) says its fields and what it does (custom_steps.runtime)."""
    group = "action"
    data: dict[str, Any] = {}
    row_id: int | None = None  # of the installed step it was made of

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        from . import runtime  # the runtime reads the network and the sandbox; not at import

        return runtime.run_item(cls, ctx, index)


def _param(field: dict[str, Any], shown_in: list[str] | None) -> dict[str, Any]:
    default = field.get("default")  # null as if it were left out: a switch with it could not be saved
    param = {"name": field["name"], "label": field["label"], "kind": field["kind"],
             "default": DEFAULTS[field["kind"]] if default is None else default, "required": bool(field.get("required"))}
    if field["kind"] == "number":
        param["signed"] = True  # nobody says that it may not be below zero
    if field.get("hint"):
        param["hint"] = field["hint"]
    if field["kind"] == "choice":
        param["choices"] = list(field["choices"])
        if param["default"] is None:
            param["default"] = field["choices"][0]
    if shown_in is not None:
        param["shown_when"] = {"operation": shown_in}
    return param


def node_type(data: dict[str, Any]) -> type[CustomStepType]:
    """The step type of a checked file."""
    operations = data["operations"]
    params: list[dict[str, Any]] = []
    if len(operations) > 1:
        params.append({"name": "operation", "label": OPERATION_LABEL, "kind": "choice",
                       "choices": [one["name"] for one in operations],
                       "choice_labels": {one["name"]: one["label"] for one in operations},
                       "default": operations[0]["name"], "required": True})
    for field in data.get("fields", []):
        used_by = [one["name"] for one in operations if field["name"] in one.get("fields", [])]
        if not used_by:
            continue
        params.append(_param(field, used_by if len(operations) > 1 else None))
    slots = []
    if data.get("credential"):
        slot = {"name": "auth", "label": SIGN_IN_LABEL, "types": [data["credential"]["kind"]]}
        # an HTTP block that says so, and every block of another protocol: it connects with the credential
        signing = [one["name"] for one in operations
                   if any(block.get("sign_in") or block["use"] in step_format.BLOCK_PROTOCOL for block in one["blocks"])]
        if not signing:
            slot["optional"] = True
        elif len(signing) < len(operations):
            slot["shown_when"] = {"operation": signing}
        slots.append(slot)
    return type(f"Custom_{data['id']}_{data['version']}", (CustomStepType,), {
        "type": type_of(data["id"], data["version"]), "label": data["name"],
        "description": data.get("description", ""), "params": params, "credential_slots": slots, "data": data})


def refresh_from(database: Any) -> None:
    """refresh() in a session of its own (at the start, once the database is migrated)."""
    with database.session() as db:
        refresh(db)


def refresh(db: Session) -> None:
    """nodes.REGISTRY with the custom steps installed now."""
    installed = {}
    for row in db.scalars(select(CustomStep).order_by(CustomStep.step_id, CustomStep.id)):
        made = installed[type_of(row.step_id, row.version)] = node_type(row.data)
        made.row_id = row.id
    for name in _here():
        if name not in installed:
            del nodes.REGISTRY[name]
    nodes.REGISTRY.update(installed)


def _here() -> dict[str, int | None]:
    return {name: step.row_id for name, step in list(nodes.REGISTRY.items()) if name.startswith(PREFIX)}


def follow(db: Session) -> None:
    """refresh() when another server installed or deleted a step: its runs come here too, and failed with "This step is
    unknown." until this one was started again (audit of 24. 12. 2026)."""
    rows = db.execute(select(CustomStep.step_id, CustomStep.version, CustomStep.id))
    if {type_of(step_id, version): row_id for step_id, version, row_id in rows} != _here():
        refresh(db)
