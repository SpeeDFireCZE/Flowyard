# SPDX-License-Identifier: AGPL-3.0-or-later
"""The batches of a loop in the records of a run, which join them (plan 93). An expression reads one batch: `index` and `items` of the step's own
items, the loop by its name, and what its other steps gave there. In which batch an item was is told by what it was made of (engine/links.py)."""
from __future__ import annotations

import dataclasses
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

from ..engine import links, loops

Gave = Callable[[str], Mapping[str, list[Any]]]  # a step's id -> its outputs


@dataclasses.dataclass(frozen=True)
class Turns:
    """How its items came to a step: all at once, in the batches of `loop`, `size` of them in each, or so that nobody can tell it
    (`is_told`): in more loops that ran again, or in a package called again."""

    loop: str | None = None
    size: int = 0
    is_told: bool = True

    @property
    def at_once(self) -> bool:
        return self.loop is None and self.is_told


@dataclasses.dataclass(frozen=True)
class Place:
    """Where a step stands among the loops of a run. `around`: those it stands in, each read by its name as its batch; `behind`: the steps
    of the others, what they gave is of batches that ended; `leading`: the steps with a way to it; `inside`: the loop whose batches came to
    it, and its steps; `joined`: the steps whose data in the records are not what a run had at once."""

    turns: Turns
    around: Collection[str]
    behind: Collection[str]
    leading: Collection[str]
    inside: Collection[str]
    joined: Collection[str]


def worked_out(definition: dict[str, Any]) -> list[str]:
    """The loops, by their ids, whose batches are as large as an expression says."""
    return [one["id"] for one in definition.get("nodes", []) if one.get("type") == loops.LOOP and isinstance((one.get("params") or {}).get("batch_size"), str)]


def size_in(console: list[Any] | None) -> int | None:
    """How large its expression made a loop's batches, as its record says it; None where that was not the same each time it ran."""
    said = {one["values"]["size"] for one in console or [] if isinstance(one, dict) and one.get("message") == loops.SIZE_SAID}
    return said.pop() if len(said) == 1 else None


class Loops:
    """The loops of a workflow, as the records of a run have them: each is worked out once, and the batch of each item too."""

    def __init__(self, definition: dict[str, Any], times: Mapping[str, int], sizes: Mapping[str, int | None]) -> None:
        """`times`: how often each step ran, by its id; a loop's are its batches. `sizes`: how large those were where an expression said it."""
        self._forward, self._times = loops.forward(definition), times
        self._bodies = {one: loops.body(one, self._forward) for one in loops.loop_ids(definition)}
        self._again = {one for one in self._bodies if times.get(one, 0) > 1}
        self._sizes = {one["id"]: one.get("params", {}).get("batch_size") for one in definition.get("nodes", []) if one.get("id") in self._again} | dict(sizes)
        self._known: dict[str, tuple[Mapping[int, int | None], dict[int, int | None]]] = {}

    def turns(self, node_id: str) -> Turns:
        return self._turns(self._around([node_id]), self._called_again(node_id))

    def place(self, node_id: str, into: Iterable[tuple[str, str]]) -> Place:
        """`into`: the connections into the step, (step, its output): of one that did not run they are all there is to know."""
        if node_id in self._times:
            around, called_again, ends = self._around([node_id]), self._called_again(node_id), {node_id}
        else:
            into = list(into)
            around = self._around([source for source, _output in into]) | {source for source, output in into if output == loops.BATCH and source in self._bodies}
            called_again, ends = any(self._called_again(source) for source, _output in into), {source for source, _output in into}
        turns = self._turns(around, called_again)
        return Place(turns=turns, around=around, behind=set().union(*(body for one, body in self._bodies.items() if one not in around)),
                     leading=loops.reached(ends, self._forward, back=True), inside={turns.loop, *self._bodies[turns.loop]} if turns.loop else set(),
                     joined=(around & self._again).union({one for one in self._times if self._called_again(one)}, *(self._bodies[one] for one in self._again)))

    def of_each(self, items: Sequence[Any], turns: Turns, gave: Gave) -> list[int | None]:
        """The batch each of the items was in; None of what the records do not say it of."""
        if turns.loop is None:
            return [None] * len(items)
        if turns.loop not in self._known:
            self._known[turns.loop] = links.places(gave(turns.loop).get(loops.BATCH, []), turns.size), {}
        return links.batches(items, *self._known[turns.loop])

    def in_turn(self, items: list[Any], turns: Turns, gave: Gave) -> list[Any] | None:
        """The items of more connections as they came to a step, one batch after another; None where it cannot be told of all."""
        if turns.at_once:
            return items
        found = self.of_each(items, turns, gave)
        return None if None in found else [one for _batch, one in sorted(zip(found, items, strict=True), key=lambda pair: pair[0])]

    def _around(self, node_ids: Iterable[str]) -> set[str]:
        return {one for one, body in self._bodies.items() if any(node_id in body for node_id in node_ids)}

    def _called_again(self, node_id: str) -> bool:
        return self._times.get(node_id, 0) > 1 and node_id not in self._bodies

    def _turns(self, around: Collection[str], called_again: bool) -> Turns:
        again = self._again.intersection(around)
        if len(again) != 1:
            return Turns(is_told=not again and not called_again)
        [loop_id] = again
        size = self._sizes[loop_id]
        return Turns(loop_id, size) if type(size) is int and size >= 1 else Turns(is_told=False)


def grouped(items: Iterable[Any], of: Iterable[int | None]) -> dict[int, list[Any]]:
    """{batch: its items, in their order}, as far as it is known."""
    groups: dict[int, list[Any]] = {}
    for one, batch in zip(items, of, strict=True):
        if batch is not None:
            groups.setdefault(batch, []).append(one)
    return groups
