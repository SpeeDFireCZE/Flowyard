# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which item an item was made of (plan 89, task 8): `origin["Orders"].email` in an expression is the item of the step Orders this
one comes from, whatever steps stand between. steps["Orders"][0] is the first one for every item: a workflow from n8n wrote
each customer the name of the first.

An item (items.Linked) holds the one it was made of, or those (Merge puts two together). A step that works item by item made of
an item what it gave for it; one that takes them all at once gives them on as they came, or says it itself. Where neither is
so, all come of its only item, or each of the one with its number when it gave as many as it got; else nobody knows, and the
expression says so. A run that waits, a step's record and so *Run this step* and the preview keep it as numbers (made_of)."""
from __future__ import annotations

import itertools
from collections.abc import Collection, Container, Iterable, Iterator, Mapping, Sequence
from typing import Any

from ..i18n_keys import N_
from . import StepFailed
from .items import Item, Linked
from .sandbox import SafeMapping

NO_ORIGIN = N_("This item does not come from one item of “{step}” alone: a step between puts items together, or runs in a loop. "
               "Say which one you mean, as steps[\"{step}\"][0].")
NOT_RUN = N_("“{step}” gave nothing before this step: there is no item of it to read.")
EACH = "="  # each item of the one with its number, in place of all the numbers
VERY = "=="  # each is that one itself: of a step turned off, of a loop's batches

Outputs = dict[str, list[Item]]


def _data(one: Any) -> int:
    """What an item is known by: its data, which are its own object and what steps["…"] holds."""
    return id(one.get("json"))


def _above(one: Any) -> tuple[Any, ...]:
    """The items an item was made of."""
    of = getattr(one, "of", None)
    if of is None:
        return ()
    return of if isinstance(of, tuple) else (of,)


def _nearest(one: Any, among: Mapping[int, Any]) -> list[Any]:
    """What `among` holds (by their data) for the item itself, else for the nearest items it was made of."""
    seen, todo, found = {id(one)}, [one], {}
    while todo:
        now = todo.pop()
        if (known := _data(now)) in among:
            found[known] = among[known]
            continue
        for source in _above(now):
            if id(source) not in seen:
                seen.add(id(source))
                todo.append(source)
    return list(found.values())


def _one_or_all(found: Sequence[Any]) -> Any:
    """As Linked.of and the numbers kept of it have them: None for none, one by itself, or all of them."""
    if len(found) > 1:
        return found
    return found[0] if found else None


class Sources:
    """The items a step takes all at once: which of them each of its own was made of."""

    def __init__(self, given: Collection[Any]) -> None:
        self._own = {key: one for one in given for key in (id(one), _data(one))}

    def of(self, made: Any) -> Any:
        """For an item as the step gave it: one of those it got, their data under new files, or what it says itself."""
        found = self._own.get(id(made))
        if found is None and isinstance(made, Mapping):
            found = self._own.get(_data(made))
        return getattr(made, "of", None) if found is None else found


def told(outputs: Outputs, given: list[Any]) -> Outputs:
    """The outputs of a step that takes all its items at once, those it said nothing of by their count."""
    made = [one for items in outputs.values() for one in items]
    silent = [one for one in made if one.of is None]
    if len(given) == 1:
        for one in silent:
            one.of = given[0]
    elif len(silent) == len(made) == len(given):
        for one, source in zip(made, given, strict=True):
            one.of = source
    return outputs


def cut(items: list[Any], batch: Iterable[Any]) -> list[Any]:
    """The items that come back into a loop, known to be made of those of its batch alone: what the steps between gave goes with
    the batch, never held by what came of it."""
    there = {_data(one): one for one in batch}
    for one in items:
        if _data(one) not in there:
            one.of = _one_or_all(tuple(_nearest(one, there)))
    return items


# --- kept -------------------------------------------------------------------------------------------------------------

def numbers(outputs: Outputs, given: list[Any]) -> dict[str, Any] | None:
    """{output: for each of its items the number of the one of `given` it was made of, several, or null; ~number where it is that
    one itself; or EACH, or VERY}."""
    at = {_data(one): number for number, one in enumerate(given)}
    itself = {id(one): number for number, one in enumerate(given)}
    found: dict[str, Any] = {}
    for name, items in outputs.items():
        if not items or not given:
            continue
        each = [~itself[id(one)] if id(one) in itself else _one_or_all(sorted(_nearest(one, at))) for one in items]
        in_order = range(len(items))
        found[name] = EACH if each == [*in_order] else VERY if each == [~number for number in in_order] else each
    return found or None


def _again(one: Any, its: Any, given: list[Any]) -> Any:
    """An item as it was kept, `its` number (numbers) with it."""
    if isinstance(its, int) and its < 0 and ~its < len(given):
        return given[~its]
    made = Linked(one)
    asked = its if isinstance(its, list) else [its]
    made.of = _one_or_all(tuple(given[number] for number in asked if isinstance(number, int) and 0 <= number < len(given)))
    return made


def again(outputs: Mapping[str, list[Any]], given: list[Any], made_of: Mapping[str, Any] | None) -> Outputs:
    """The outputs as they were kept, their items knowing which of `given` they were made of."""
    if not made_of:
        return told({name: [Linked(one) for one in items] for name, items in outputs.items()}, given)
    made = {}
    for name, items in outputs.items():
        kept = made_of.get(name) or []
        if kept in (EACH, VERY):
            kept = [number if kept == EACH else ~number for number in range(len(items))]
        made[name] = [_again(one, its, given) for one, its in itertools.zip_longest(items, kept[:len(items)])]
    return made


# --- read -------------------------------------------------------------------------------------------------------------

class Origins(SafeMapping):
    """`origin` in expressions: by the name of a step, the data of its item this one was made of. The one item of a step that
    gave no more is everybody's; not of a step whose data are of another batch (`stale`)."""

    __slots__ = ("_item", "_places", "_stale", "_steps")

    def __init__(self, item: Any, steps: Mapping[str, list[Any]], stale: Container[str] = (), places: dict[str, Any] | None = None) -> None:
        self._item, self._steps, self._stale = item, steps, stale
        self._places = {} if places is None else places  # kept for the other items of the step

    def __getitem__(self, name: str) -> Any:
        rows = self._steps.get(name)
        if not rows:
            raise StepFailed(NOT_RUN, step=str(name))
        if name not in self._places:
            self._places[name] = {id(row): row for row in rows}
        found = _nearest(self._item, self._places[name])
        if len(found) == 1:
            return found[0]
        if found or len(rows) > 1 or name in self._stale:
            raise StepFailed(NO_ORIGIN, step=str(name))
        return rows[0]

    def __contains__(self, name: object) -> bool:
        return name in self._steps

    def __iter__(self) -> Iterator[str]:
        return iter(self._steps)

    def __len__(self) -> int:
        return len(self._steps)
