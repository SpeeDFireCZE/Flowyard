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
NOT_KEPT = N_("This cannot be shown here: the data kept of the run do not say which item of “{step}” this one was made of. A run itself knows more.")
EACH = "="  # each item of the one with its number, in place of all the numbers
VERY = "=="  # each is that one itself: of a step turned off, of a loop's batches

Outputs = dict[str, list[Item]]
OF_NOTHING = -1  # the batch of an item that was made of none of the loop's
UNTOLD = Linked({})  # in place of what an item was made of, where the records of a run do not say it (runs/preview.py)


class Untold(StepFailed):
    """What a run knows and its records do not say: no fault of the expression."""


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
    """What `among` holds (by their data) for the item itself, else for the nearest items it was made of; UNTOLD where one leads there."""
    seen, todo, found = {id(one)}, [one], {}
    while todo:
        now = todo.pop()
        if (known := _data(now)) in among or now is UNTOLD:
            found[known] = among.get(known, now)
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
    if not given or not any(outputs.values()):
        return None
    at = {_data(one): number for number, one in enumerate(given)}
    itself = {id(one): number for number, one in enumerate(given)}
    return shortened({name: [~itself[id(one)] if id(one) in itself else _one_or_all(sorted(_nearest(one, at))) for one in items]
                      for name, items in outputs.items() if items})


def shortened(made_of: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The numbers with EACH or VERY in place of all of an output's, where they are that."""
    return {name: next((mark for mark in (EACH, VERY) if kept == _spelled(mark, len(kept))), kept) for name, kept in (made_of or {}).items()} or None


def _spelled(kept: Any, count: int) -> list[Any]:
    """The numbers of `count` items of an output, each written out; null for those it says nothing of."""
    if kept in (EACH, VERY):
        return [number if kept == EACH else ~number for number in range(count)]
    return [*(kept or ())[:count], *itertools.repeat(None, count - len(kept or ()))]


def joined(made_of: dict[str, Any] | None, had: Mapping[str, int], more: Mapping[str, Any] | None, has: Mapping[str, int], given: int) -> dict[str, Any]:
    """The numbers of two batches of a loop in one record (kept.join): an output `had` so many items of the earlier ones and `has` so many
    now, and `given` items came to the step before those of this one. The lists grow as they are: a loop has thousands of batches."""
    found = made_of or {}
    for name, count in has.items():
        if (new := count - had.get(name, 0)) > 0:
            if not isinstance(found.get(name), list) or len(found[name]) != count - new:
                found[name] = _spelled(found.get(name), count - new)
            found[name] += [_later(one, given) for one in _spelled((more or {}).get(name), new)]
    return found


def _later(number: Any, by: int) -> Any:
    """What was number 0 of the batch is number `by` of them all."""
    if isinstance(number, list):
        return [one + by for one in number]
    return number if number is None else number + by if number >= 0 else number - by


def _again(one: Any, its: Any, given: list[Any]) -> Any:
    """An item as it was kept, `its` number (numbers) with it."""
    asked = [number for number in (its if isinstance(its, list) else [its]) if isinstance(number, int)]
    found = tuple(given[at] for at in (~number if number < 0 else number for number in asked) if at < len(given))
    if found and asked[0] < 0 and found[0] is not UNTOLD:
        return found[0]
    return Linked(one, of=_one_or_all(found))


def again(outputs: Mapping[str, list[Any]], given: list[Any], made_of: Mapping[str, Any] | None) -> Outputs:
    """The outputs as they were kept, their items knowing which of `given` they were made of."""
    if made_of is None:
        return told({name: [Linked(one) for one in items] for name, items in outputs.items()}, given)
    return {name: [_again(one, its, given) for one, its in zip(items, _spelled(made_of.get(name), len(items)), strict=True)]
            for name, items in outputs.items()}


def places(loop: Iterable[Any], size: int) -> dict[int, int | None]:
    """The batch of each item of a loop, `size` of them in one, by its data; None for one that came in two of them."""
    at: dict[int, int | None] = {}
    for number, one in enumerate(loop):
        batch, data = number // size, _data(one)
        at[data] = batch if at.get(data, batch) == batch else None
    return at


def batches(items: Iterable[Any], at: Mapping[int, int | None], known: dict[int, int | None]) -> list[int | None]:
    """In which batch each item was, by the items of the loop (`at`: places) it is or was made of; None where nobody can say. `known`: what
    was found before, by the items' ids: the steps of a loop stand in a row, and each way up is gone once for all of them."""
    return [None if (batch := _batch(one, at, known)) == OF_NOTHING else batch for one in items]


def _batch(one: Any, at: Mapping[int, int | None], known: dict[int, int | None]) -> int | None:
    todo = [one]
    while todo:
        now = todo.pop()
        if id(now) in known:
            continue
        if (data := _data(now)) in at:
            known[id(now)] = at[data]
            continue
        above = _above(now)
        if waiting := [source for source in above if id(source) not in known]:
            todo += [now, *waiting]
            continue
        found = {known[id(source)] for source in above} - {OF_NOTHING}  # one made anew beside one of the loop says nothing against it
        known[id(now)] = None if now is UNTOLD or len(found) > 1 else found.pop() if found else OF_NOTHING
    return known[id(one)]


# --- read -------------------------------------------------------------------------------------------------------------

class Origins(SafeMapping):
    """`origin` in expressions: by the name of a step, the data of its item this one was made of. The one item of a step that
    gave no more is everybody's; not of a step whose data are of another batch (`stale`). `unsure`: the steps of which a preview has other
    data than the run had there: that an item was made of none of them says nothing."""

    __slots__ = ("_item", "_places", "_stale", "_steps", "_unsure")

    def __init__(self, item: Any, steps: Mapping[str, list[Any]], stale: Container[str] = (), places: dict[str, Any] | None = None,
                 unsure: Container[str] = ()) -> None:
        self._item, self._steps, self._stale, self._unsure = item, steps, stale, unsure
        self._places = {} if places is None else places  # kept for the other items of the step

    def __getitem__(self, name: str) -> Any:
        rows = self._steps.get(name)
        if not rows:
            raise StepFailed(NOT_RUN, step=str(name))
        if name not in self._places:
            self._places[name] = {id(row): row for row in rows}
        found = _nearest(self._item, self._places[name])
        known = [one for one in found if one is not UNTOLD]
        is_told = len(known) == len(found)
        if is_told and len(found) == 1:
            return found[0]
        if name in self._unsure or (not is_told and (known or len(rows) > 1 or name in self._stale)):
            raise Untold(NOT_KEPT, step=str(name))
        if known or len(rows) > 1 or name in self._stale:
            raise StepFailed(NO_ORIGIN, step=str(name))
        return rows[0]

    def __contains__(self, name: object) -> bool:
        return name in self._steps

    def __iter__(self) -> Iterator[str]:
        return iter(self._steps)

    def __len__(self) -> int:
        return len(self._steps)
