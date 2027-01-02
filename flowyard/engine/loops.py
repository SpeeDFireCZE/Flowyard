# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of loops in a definition (spec 2026-11-29-flowyard-flow-control-design.md; plan 20).

A Loop in batches step has the inputs main and back and the outputs batch and done. A connection into
a loop's back is a way back: the only connection that may close a circle. A loop's body is the steps
reached from its batch without the ways back and without passing the loop. The check of a definition,
the engine and the import of a file from n8n read loops through these functions alone."""
from __future__ import annotations

from collections.abc import Container, Iterable
from typing import Any

from ..i18n_keys import N_

LOOP = "loop"
BACK, BATCH, DONE = "back", "batch", "done"
MAX_BATCH = 10_000  # items in a batch
SIZE_SAID = N_("Items in a batch: {size}")  # in the loop's console, when an expression gave it: the records of a run say it nowhere else


def loop_ids(definition: dict[str, Any]) -> set[str]:
    return {node["id"] for node in definition.get("nodes", []) if node.get("type") == LOOP}


def is_back(edge: dict[str, Any], loops: Container[str]) -> bool:
    return edge.get("to") in loops and edge.get("input") == BACK


def forward(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """The connections but the ways back: they never close a circle in a definition that passes the check."""
    loops = loop_ids(definition)
    return [edge for edge in definition.get("edges", []) if not is_back(edge, loops)]


def live(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """The connections turned on: one turned off brings nothing."""
    return [edge for edge in definition.get("edges", []) if not edge.get("disabled")]


def reached(starts: Iterable[str], edges: Iterable[dict[str, Any]], *, back: bool = False) -> set[str]:
    """The steps the connections lead to from `starts`, and those; `back`: the ones they lead from. In time with the
    size of the workflow: asked for every step over every connection, five hundred loops one in another kept the whole
    server busy for minutes with one save (audit of 24. 12. 2026)."""
    begin, end = ("to", "from") if back else ("from", "to")
    next_to: dict[str, list[str]] = {}
    for edge in edges:
        next_to.setdefault(edge[begin], []).append(edge[end])
    found = set(starts)
    frontier = list(found)
    while frontier:
        for one in next_to.get(frontier.pop(), ()):
            if one not in found:
                found.add(one)
                frontier.append(one)
    return found


def body(loop_id: str, edges: list[dict[str, Any]]) -> set[str]:
    """The steps reached from the loop's batch along `edges` (the forward ones), never through the loop."""
    batch = [edge["to"] for edge in edges if edge["from"] == loop_id and edge["output"] == BATCH]
    return reached(batch, (edge for edge in edges if edge["from"] != loop_id)) - {loop_id}


def strays(loop_id: str, edges: list[dict[str, Any]], bodies: dict[str, set[str]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The connections no loop may have: (those that bring the steps of its batch items from outside it, the ways back that do not
    come from its batch, or come from a loop inside it, which runs the step for each of its own batches: the way back would skip
    them, I2). `bodies`: the body of every loop, each worked out once."""
    inside = bodies[loop_id]
    inner = [other for other in bodies if other in inside]
    into = [edge for edge in edges if edge["to"] in inside and edge["from"] not in inside
            and (edge["from"], edge["output"]) != (loop_id, BATCH) and not is_back(edge, bodies)]
    back = [edge for edge in edges if edge["to"] == loop_id and edge["input"] == BACK
            and (edge["from"] not in inside or any(edge["from"] in bodies[other] for other in inner))]
    return into, back
