# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connections of a workflow exported from n8n (plan 79) as Flowyard's: by the outputs and inputs in n8n's order, a way
back into a loop (n8n has one input), and none that no workflow here may have. n8n goes round by any connection and leads one
from anywhere into a loop's batch; here only a Loop goes round and its batch takes its items from it alone, so such a
connection is left out and said, where it refused the whole file (review of plan 89)."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from .. import definitions
from ..engine import loops
from ..i18n_keys import N_
from ..nodes.values import as_dict, as_list
from ..projects import FieldProblem, Invalid

LEFT_OUT = N_("From n8n: its connection to “{step}” is left out: here only a Loop in batches goes round, and its batch takes no items "
              "from elsewhere.")
ROUNDS = 10  # of leaving out only the connections that cannot be, for all the loops at once
FEW = 40  # loops looked at one after another

Edge = dict[str, str]


def too_many() -> Invalid:
    return Invalid([FieldProblem("file", definitions.TOO_MANY, {"steps": definitions.MAX_STEPS, "edges": definitions.MAX_EDGES})])


def targets(connections: dict[str, Any]) -> Iterator[tuple[str, int, str, int]]:
    """(from, the number of its output, to, the number of its input) of each connection of the file, by n8n's names."""
    for source, kinds in connections.items():
        for output, found in enumerate(as_list(as_dict(kinds).get("main"))):
            for target in map(as_dict, as_list(found)):
                if isinstance(target.get("node"), str):
                    number = target.get("index", 0)
                    yield source, output, target["node"], number if isinstance(number, int) and not isinstance(number, bool) else 0


def edge_of(source: str, output: str, target: str, into: str) -> Edge:
    return {"from": source, "output": output, "to": target, "input": into}


def unique(edges: Iterable[Edge]) -> list[Edge]:
    """Each connection once."""
    return list({tuple(edge.values()): edge for edge in edges}.values())


def _walked(ids: list[str], edges: list[Edge]) -> tuple[list[str], list[Edge]]:
    """(the steps in the order they are come to from the starts on, the connections that lead back to a step on the way to
    them)."""
    after: dict[str, list[Edge]] = {step_id: [] for step_id in ids}
    for edge in edges:
        after[edge["from"]].append(edge)
    led_to = {edge["to"] for edge in edges}
    closing: list[Edge] = []
    way: list[tuple[str, Iterator[Edge]]] = []  # the steps on it, each with its connections not looked at yet
    on_the_way: set[str] = set()
    seen: dict[str, None] = {}

    def go_to(step_id: str) -> None:
        way.append((step_id, iter(after[step_id])))
        on_the_way.add(step_id)
        seen[step_id] = None

    for start in [*(step_id for step_id in ids if step_id not in led_to), *ids]:
        if start not in seen:
            go_to(start)
        while way:
            step_id, rest = way[-1]
            edge = next(rest, None)
            if edge is None:
                on_the_way.discard(step_id)
                way.pop()
            elif edge["to"] in on_the_way:
                closing.append(edge)
            elif edge["to"] not in seen:
                go_to(edge["to"])
    return [*seen], closing


def forward(edges: list[Edge], looped: set[str]) -> list[Edge]:
    """The connections but the ways back into the loops `looped`."""
    return [edge for edge in edges if not loops.is_back(edge, looped)]


def _ways_back(ids: list[str], edges: list[Edge], looped: set[str]) -> list[Edge]:
    """A connection into a Loop from a step its batch leads to is the batch's way back. A loop before those inside it: a step
    of theirs may lead back to it, and what it leads to is not theirs."""
    order, _closing = _walked(ids, edges)
    for loop in (step_id for step_id in order if step_id in looped):
        inside = loops.body(loop, forward(edges, looped))
        for edge in edges:
            if edge["to"] == loop and edge["from"] in inside:
                edge["input"] = loops.BACK
    return unique(edges)  # a way back may now repeat another connection


def allowed(ids: list[str], edges: list[Edge], loop_ids: list[str]) -> tuple[list[Edge], list[Edge]]:
    """(the connections a workflow here may have, those left out)."""
    looped, out = set(loop_ids), []
    edges = _ways_back(ids, unique(edges), looped)

    def leave(odd: Iterable[Edge]) -> None:
        nonlocal edges
        gone = {id(edge): edge for edge in odd}  # of two loops, one in the other, both may name it
        out.extend(gone.values())
        edges = [edge for edge in edges if id(edge) not in gone]

    def strays() -> dict[str, tuple[list[Edge], list[Edge]]]:
        """The loops that have connections no loop may have: those into its batch, and its ways back."""
        ahead = forward(edges, looped)
        bodies = {loop: loops.body(loop, ahead) for loop in loop_ids}
        return {loop: odd for loop in loop_ids if any(odd := loops.strays(loop, edges, bodies))}

    leave(_walked(ids, forward(edges, looped))[1])
    few = len(loop_ids) <= FEW
    for _round in range(FEW * 2 if few else ROUNDS):
        odd = [*strays().values()]
        if not odd:
            return edges, out
        # two loops may share a step: once one has it to itself, nothing is wrong with the other's connections
        odd = odd[:1] if few else odd
        into = [edge for one, _back in odd for edge in one]  # without them a way back may be one
        leave(into or [edge for _into, one in odd for edge in one])
    while odd := strays():  # a knot nobody ties by hand: these loops lose their batches
        leave(edge for edge in edges if edge["from"] in odd and edge["output"] == loops.BATCH or edge["to"] in odd and loops.is_back(edge, looped))
    return edges, out
