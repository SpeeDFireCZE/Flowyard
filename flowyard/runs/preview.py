# SPDX-License-Identifier: AGPL-3.0-or-later
"""The preview of an expression (spec 2026-11-29-flowyard-regex-and-step-data-design.md; plan 18):
what `{{ }}` gives for the first item of a step's input in a run of the workflow, with the outputs of
the steps that ran before it, as the run recorded them (the data a record keeps), in the same
sandbox and with the same limits as a run. For one who reads the workflow; a run of another workflow
is not found. For an editor of the workflow: the preview is the editor's, and it runs the server's time."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import nodes, roles, workflows
from .. import variables as project_vars
from ..engine import items as item_tools
from ..engine.expressions import ExpressionError, SafeMapping, default_engine
from ..i18n import translate
from ..i18n_keys import N_
from ..models import Execution, ExecutionStep, utcnow
from ..projects import FieldProblem, Invalid, NotFound

MAX_EXPRESSION = 2000
MAX_SHOWN = 2000
TOO_LONG = N_("An expression to preview has at most 2000 characters.")


def _shown(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN] + "…"


def _input_before(definition: dict[str, Any], node_id: str, records: dict[str, Any]) -> list[Any] | None:
    """The items a step that did not run would get from the steps before it that did, joined as the engine joins
    them (its inputs in their order, the connections in theirs); None when none of them gave anything there."""
    node = next((one for one in definition.get("nodes", []) if one.get("id") == node_id), None)
    kind = nodes.REGISTRY.get((node or {}).get("type"))
    by_input: dict[str, list[Any]] = {name: [] for name in (kind.inputs if kind else ())}  # in the step's order
    gave = False
    for edge in definition.get("edges", []):
        if edge.get("to") != node_id or edge.get("disabled") or edge.get("input") == "back":
            continue
        record = records.get(edge.get("from"))
        if record is None or record.status not in ("success", "skipped"):
            continue
        gave = True
        by_input.setdefault(edge.get("input", "main"), []).extend((record.outputs or {}).get(edge.get("output"), []))
    return [one for items in by_input.values() for one in items] if gave else None


class _NoVariables(SafeMapping):
    """`vars` for somebody given only the workflow: asking for one says they are not theirs, as a run of theirs."""

    __slots__ = ()

    def _refuse(self) -> Any:
        raise ExpressionError(translate(project_vars.NOT_THEIRS["read"]))

    def __getitem__(self, name: str) -> Any:
        return self._refuse()

    def __iter__(self) -> Any:
        return self._refuse()

    def __len__(self) -> int:
        return self._refuse()


def preview(db: Session, viewer: Any, workflow_id: int, *, expression: str, run_id: int, node_id: str) -> dict[str, Any]:
    """{"ran": whether the step ran in the run, "result": the text it gives, "error": why not}."""
    workflow = workflows.get_visible(db, viewer, workflow_id)
    # Only who edits the step needs it: a preview runs the server's time (review of plan 18, I2).
    roles.require_workflow(db, viewer, workflow, "editor")
    if len(expression) > MAX_EXPRESSION:
        raise Invalid([FieldProblem("expression", TOO_LONG)])
    run = db.get(Execution, run_id) if 0 < run_id < 2**63 else None  # the ids a database holds (M6)
    if run is None or run.workflow_id != workflow.id:
        raise NotFound()
    steps = db.scalars(select(ExecutionStep).where(ExecutionStep.execution_id == run.id)
                       .order_by(ExecutionStep.position)).all()
    this = next((step for step in steps if step.node_id == node_id), None)
    if this is None:  # not run yet: what the steps before it gave, as its window shows (review of plan 26, M4)
        given = _input_before(run.definition or {}, node_id, {step.node_id: step for step in steps})
        if given is None:
            return {"ran": False, "result": None, "error": None}
        position = len(steps)
    else:
        given, position = this.input or [], this.position
    first = given[0] if given else {"json": {}}
    context = {"json": first.get("json", {}), "binary": item_tools.files_of(first), "index": 0,
               "items": item_tools.data_of(given),
               "steps": {step.node_name: [one.get("json", {}) for items in (step.outputs or {}).values() for one in items]
                         for step in steps if step.position < position},
               "workflow": {"id": workflow.id, "name": workflow.name},
               "execution": {"id": run.id, "environment": run.environment,
                             "started_at": (run.started_at or run.queued_at).isoformat()},
               "now": utcnow(),
               # as now (plan 39), for somebody of the project (the owner, 13. 12.)
               "vars": (project_vars.read(db, workflow.project_id, [], run.environment)
                        if project_vars.open_to(db, viewer, workflow.project_id) else _NoVariables())}
    try:
        return {"ran": True, "result": _shown(default_engine.evaluate(expression, context)), "error": None}
    except ExpressionError as error:
        return {"ran": True, "result": None, "error": str(error)[:500]}
