# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of loops in a definition (spec 2026-11-29-flowyard-flow-control-design.md; plan 20).

A Loop in batches step has the inputs main and back and the outputs batch and done. A connection into
a loop's back is a way back: the only connection that may close a circle. A loop's body is the steps
reached from its batch without the ways back and without passing the loop. The check of a definition
and the engine read loops through these functions alone."""
from __future__ import annotations

from typing import Any

LOOP = "loop"
BACK, BATCH, DONE = "back", "batch", "done"
MAX_BATCH = 10_000  # items in a batch


def loop_ids(definition: dict[str, Any]) -> set[str]:
    return {node["id"] for node in definition.get("nodes", []) if node.get("type") == LOOP}


def is_back(edge: dict[str, Any], loops: set[str]) -> bool:
    return edge.get("to") in loops and edge.get("input") == BACK


def forward(definition: dict[str, Any]) -> list[dict[str, Any]]:
    """The connections but the ways back: they never close a circle in a definition that passes the check."""
    loops = loop_ids(definition)
    return [edge for edge in definition.get("edges", []) if not is_back(edge, loops)]


def body(definition: dict[str, Any], loop_id: str, edges: list[dict[str, Any]] | None = None) -> set[str]:
    """The steps reached from the loop's batch along `edges` (the forward ones), never through the loop."""
    edges = forward(definition) if edges is None else edges
    found: set[str] = set()
    frontier = [edge["to"] for edge in edges if edge["from"] == loop_id and edge["output"] == BATCH]
    while frontier:
        current = frontier.pop()
        if current == loop_id or current in found:
            continue
        found.add(current)
        frontier += [edge["to"] for edge in edges if edge["from"] == current]
    return found
