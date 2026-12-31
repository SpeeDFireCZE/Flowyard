# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a converted workflow from n8n (plan 79) needs once its connections are known: data that are elsewhere here, or have
another name. A form's fields have names of their own, a command's output is `command.output` where n8n's is `stdout`, a sum is
`join_name` where n8n's is `concatenated_name`, a call's file is always "file"; and a step may have got another name.

So in the {{ }} of what they lead to, also through the steps that only pass items on (a condition behind a call read
nothing: the owner, 27. 12. 2026), `json["City name"]` reads `json.city_name`; so does `origin["Form"]["City name"]`
anywhere, and a setting that names a field of the item.

The items of a step may come by several ways, of steps that hold their data each in its own way: what they all have in one
place is read there, for anything else the step says that it is to be checked, and one that pairs the items of two ways by such
a field pairs nothing at all: everything would be "only in B", and what deletes behind it would delete it (review of plan 89).
Code keeps its code: it is said to be checked (flowyard/foreign/steps.py)."""
from __future__ import annotations

import functools
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

from .. import nodes
from ..engine import is_off, loops
from ..i18n_keys import N_
from ..nodes.values import names, written_names
from .made import Made, Said
from .texts import Texts, in_blocks, over_texts, path_of, quoted
from .wires import Edge, forward

WHOLE_ITEM = N_("From n8n: this step takes the whole item, and what n8n's was stands in its field {field} here: check it.")
UNTOUCHED = ("code",)  # its code is the user's to check
# In an expression whose texts in quotes are held as their numbers (texts.Texts)
PART = re.compile(r'\.(?P<name>\w+)|\["(?P<text>[0-9]+)"\]|\[(?P<number>[0-9]{1,9})\]')
READ = re.compile(r'''(?<![\w.$\]])(?:
    (?P<here>json|items\[-?[0-9]+\])(?!\w)  # the item, or one of those that came with it
    |steps\["(?P<step>[0-9]+)"\](?:\[(?P<number>-?[0-9]+)\])?  # one that another step gave, or all of them
    |origin\["(?P<origin>[0-9]+)"\]  # the one this item was made of
    )(?P<way>(?:\.\w+|\["[0-9]+"\]|\[[0-9]{1,9}\])*)''', re.VERBOSE)
FILE = re.compile(r'(?<![\w.$\]])binary(?:\.(?P<name>\w+)|\["(?P<text>[0-9]+)"\])')
LONGEST = 5  # names of a path of theirs that may have another place here
MOST_NAMES = 1000  # kept of what the steps on one way add
MOST_WAYS = 8  # that differ, kept of those items come by
MOST_SAID = 10  # other names in a whole item
# the input whose items a step gives to an output, where it is not all of them
SIDES = {("loop", "batch"): "main", ("loop", "done"): "back",
         ("compare", "same"): "a", ("compare", "only_a"): "a", ("compare", "only_b"): "b"}
PAIRS_BY = {"compare": "keys", "merge": "field"}  # the setting that names the fields a step pairs its two inputs by
# the steps that take the whole item: while a setting has one of the values, or always
TAKES_ALL: dict[str, tuple[str, tuple[str, ...]] | None] = {
    "respondToWebhook": ("body", ("first_item", "all_items")), "toFile": ("format", ("csv", "json")),
    "removeDuplicates": ("compare", ("all",)), "aggregate": ("mode", ("items",)), "compare": None, "runWorkflow": None}

Path = tuple[str | int, ...]  # from an item to a field of it: ("to", 0, "address")
Place = Path | str | None  # where a field of theirs is here: a path, an expression ({item}: the item), or nowhere
Vertex = tuple[str, bool]  # a step's id, and whether it is the Done of that loop


@dataclass(frozen=True)
class Data:
    """How the items one step made hold here what n8n's hold. `within`: where all of it is; `names`: a path of theirs whose place is
    another one here; `files`: their name of a file -> the one here, "*" for whatever its name was; `more`: the steps that left in
    them what came, where n8n's gave their own fields alone."""
    within: Path = ()
    names: Mapping[str, Place] = field(default_factory=dict)
    files: Mapping[str, str | None] = field(default_factory=dict)
    more: tuple[str, ...] = ()

    def place(self, theirs: Sequence[str | int]) -> tuple[Place, int]:
        """(where the path of theirs begins here, how many of its names that stands for)."""
        for count in range(min(len(theirs), LONGEST), 0, -1):
            name = ".".join(map(str, theirs[:count]))
            if name in self.names:  # as it is there: so is every way that says nothing of it
                return ((), 0) if self.names[name] == tuple(theirs[:count]) else (self.names[name], count)
        return self.within, 0

    def file(self, theirs: str) -> str | None:
        return self.files.get(theirs, self.files.get("*", theirs))

    def _elsewhere(self) -> Iterator[tuple[str, Path]]:
        """The fields whose place is not `within`, where the rest is."""
        for theirs, place in self.names.items():
            if isinstance(place, tuple) and not (self.within and place[:len(self.within)] == self.within):
                yield theirs, place

    @functools.cached_property
    def _apart(self) -> frozenset[str]:
        """The objects of theirs a part of which stands beside `within`: a Set put a field into one."""
        return frozenset(over for name, _place in self._elsewhere() for over in ("", *_above(name))) if self.within else frozenset()

    def is_apart(self, theirs: Sequence[str | int]) -> bool:
        return ".".join(map(str, theirs)) in self._apart

    def renamed(self) -> list[str]:
        return [f"{theirs} → {'.'.join(map(str, place))}" for theirs, place in self._elsewhere() if place != tuple(theirs.split("."))]

    def with_fields(self, added: Iterable[str], names: Mapping[str, Place], files: Mapping[str, str]) -> Data:
        """The same items with the fields `added` to them; `names`, `files`: what the step that did it calls otherwise here."""
        if self.within or self.names:  # else what was added hides nothing
            names = {**{name: tuple(name.split(".")) for name in added if "{{" not in name}, **names}
        if not names and not files or len(self.names) + len(names) > MOST_NAMES:
            return self
        kept = {name: place for name, place in self.names.items() if not any(over in names for over in _above(name))}
        return replace(self, names={**kept, **names}, files={**self.files, **files})


PLAIN = Data()
OF_BOTH = {("compare", "different"): (PLAIN,)}  # the two items, each by itself


def _above(name: str) -> Iterator[str]:
    """What holds the field: a.b and a of a.b.c."""
    while name := name.rpartition(".")[0]:
        yield name


def _different(ways: Iterable[Data]) -> tuple[Data, ...]:
    """Each way once, those of them that are kept."""
    found: list[Data] = []
    for one in ways:
        if len(found) < MOST_WAYS and one not in found:
            found.append(one)
    return tuple(found)


@dataclass
class Items:
    """The items a step reads, by the ways they come; what is not where it is read is told to `said`."""
    ways: tuple[Data, ...]  # one at least
    said: Said

    def find(self, theirs: Sequence[str | int]) -> tuple[Path | str, int]:
        """(where the path of theirs begins here, how many of its names that stands for)."""
        found = list(dict.fromkeys(one.place(theirs) for one in self.ways))
        if not theirs:
            self.say_whole()
        if len(found) > 1 or any(one.is_apart(theirs) for one in self.ways):
            self.said.mixed.append(".".join(map(str, theirs)) or "$json")
        place, count = next((one for one in found if one[0] is not None), found[0])
        if place is None:
            self.said.missing.append(".".join(map(str, theirs[:count])))
            return (), 0
        return place, count

    def say_whole(self) -> None:
        """Somebody takes such an item whole: what is not the same in it as there is said."""
        for one in self.ways:
            self.said.renamed += one.renamed()[:MOST_SAID]
            self.said.more += one.more

    def path(self, theirs: str) -> str:
        """A field's name in a setting, such as lines.price, as it is here."""
        parts = theirs.strip().split(".")
        place, count = self.find(parts)
        if isinstance(place, str):  # an expression gives it, and no field does
            self.said.missing.append(theirs.strip())
            return theirs.strip()
        return ".".join(map(str, [*place, *parts[count:]]))

    def file(self, theirs: str) -> str:
        found = list(dict.fromkeys(one.file(theirs) for one in self.ways))
        if len(found) > 1:
            self.said.mixed.append(theirs)
        if found[0] is None:
            self.said.missing.append(theirs)
        return found[0] or theirs


@dataclass
class Step:
    """A step of the converted workflow: as the definition has it, as it was made, and what is to be said of it."""
    step: dict[str, Any]
    made: Made
    said: Said

    @property
    def title(self) -> str:
        """Its name as a sentence has it."""
        return f"“{self.step['name']}”"

    def becomes(self, made: Made) -> None:
        """Another step takes its place, with its name, its settings and its connections."""
        self.made = made
        self.step.update(type=made.type, type_version=nodes.REGISTRY[made.type].type_version, params=made.params)


def loops_in(steps: Mapping[str, Step]) -> list[str]:
    """The ids of the Loops, in the order of the file."""
    return [step_id for step_id, one in steps.items() if one.step["type"] == loops.LOOP]


# --- reading the data -------------------------------------------------------------------------------------------------

Named = Callable[[str], tuple[str, tuple[Data, ...]]]  # n8n's name of a step -> (its name here, how its items hold their data)


def _rewritten(source: str, here: Items, named: Named) -> str:
    """The expression reading data where they are here."""
    texts = Texts()

    def written(name: str) -> str:
        return texts.hold(quoted(name))

    def name_of(part: re.Match[str]) -> str | int:
        """What a part of a way names: .name, ["name"] or [0]."""
        if part["number"]:
            return int(part["number"])
        return part["name"] or texts.said(part["text"])

    def read(match: re.Match[str]) -> str:
        reader, items, parts = match["here"], here, list(PART.finditer(match["way"]))
        if reader is None:  # a step, by n8n's name of it
            name, ways = named(texts.said(match["step"] or match["origin"]))
            if match["step"] and match["number"] is None:
                return f"steps[{written(name)}]{match['way']}"
            reader = f"steps[{written(name)}][{match['number']}]" if match["step"] else f"origin[{written(name)}]"
            items = Items(ways, here.said)
        place, count = items.find([name_of(part) for part in parts[:LONGEST]])
        rest = "".join(part[0] for part in parts[count:])
        if isinstance(place, str):
            made = texts.out_of(place).replace("{item}", reader)
            return (f"({made})" if " " in made else made) + rest
        return reader + path_of(place, written) + rest

    def file(match: re.Match[str]) -> str:
        return "binary" + path_of([here.file(match["name"] or texts.said(match["text"]))], written)

    return texts.back_into(FILE.sub(file, READ.sub(read, texts.out_of(source))))


def _in_text(text: str, here: Items, named: Named) -> str:
    """The text with each expression in it _rewritten."""
    return in_blocks(text, lambda source: "{{" + _rewritten(source, here, named) + "}}")


def _rename_in_settings(one: Step, here: Items) -> None:
    """The settings that name a field of the item (Split Out's, a row of Sort), or a file of it, take the names here."""

    def put(holder: dict[str, Any], param: dict[str, Any]) -> None:
        given = holder.get(param["name"])
        if param.get("from_input") in ("field", "list") and isinstance(given, str) and given.strip() and "{{" not in given:
            holder[param["name"]] = written_names(map(here.path, names(given))) if param.get("several") else here.path(given)

    kind, params = one.step["type"], one.step["params"]
    for param in nodes.REGISTRY[kind].params:
        put(params, param)
        if param["kind"] == "rows":
            for row in params.get(param["name"], ()):
                for column in param["columns"]:
                    put(row, column)
    if kind == "renameKeys":  # an old name, and the new one
        params["pairs"] = [row if "{{" in row["name"] else {**row, "name": here.path(row["name"])} for row in params["pairs"]]
    for param, given in one.made.file_params.items():
        if (name := here.file(given)) != given:
            params[param] = name


def _say_whole_item(one: Step, here: Items) -> None:
    """Said when the step takes the whole item, and it is not the same here: what n8n's was may be a part of it."""
    if one.step["type"] not in TAKES_ALL:
        return
    when = TAKES_ALL[one.step["type"]]
    if when is None or one.step["params"].get(when[0]) in when[1]:
        here.say_whole()
        if within := next((way.within for way in here.ways if way.within), None):
            one.said.say(WHOLE_ITEM, field=".".join(map(str, within)))


# --- how the data go through the workflow -----------------------------------------------------------------------------

def _in_order(steps: dict[str, Step], edges: list[Edge], looped: set[str]) -> Iterator[Vertex]:
    """Each step behind those it gets its items from, and a loop's Done behind the steps of its batch; what a circle leaves over,
    as the file has it."""
    behind: dict[Vertex, list[Vertex]] = {(step_id, False): [(step_id, True)] if step_id in looped else [] for step_id in steps}
    behind |= {(step_id, True): [] for step_id in steps if step_id in looped}
    for edge in edges:
        source = edge["from"], edge["from"] in looped and edge["output"] == loops.DONE
        behind[source].append((edge["to"], loops.is_back(edge, looped)))
    before = Counter(one for ones in behind.values() for one in ones)  # how many are still to come before each
    done: set[Vertex] = set()
    for first in [*(one for one in behind if not before[one]), *behind]:
        ready = [first]
        while ready:
            now = ready.pop()
            if now in done:
                continue
            done.add(now)
            yield now
            for one in behind[now]:
                before[one] -= 1
                if not before[one]:
                    ready.append(one)


class _Trace:
    """How the items that come to each input, and those each output gives, hold their data."""

    def __init__(self, steps: dict[str, Step], edges: list[Edge]) -> None:
        self.steps = steps
        looped = set(loops_in(steps))
        ahead = forward(edges, looped)
        self.bodies = {step_id: loops.body(step_id, ahead) for step_id in looped}
        self.came: dict[tuple[str, str], tuple[Data, ...]] = {}  # to (a step, its input)
        self.gives: dict[tuple[str, str], tuple[Data, ...]] = {}  # from (a step, its output)
        self.unpaired: dict[str, list[str]] = {}  # a step that would pair by fields -> those it cannot
        sources: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for edge in edges:
            sources.setdefault((edge["to"], edge["input"]), []).append((edge["from"], edge["output"]))
        for step_id, is_done in _in_order(steps, edges, looped):
            for name in (loops.BACK,) if is_done else steps[step_id].made.inputs:
                self.came[step_id, name] = _different(way for source in sources.get((step_id, name), ())
                                                      for way in self.gives.get(source, ()))
            if is_done:  # a loop that is turned off gives on what came
                back = () if is_off(steps[step_id].step) else self.came[step_id, loops.BACK]
                self.gives[step_id, loops.DONE] = back or self.into(step_id)
            elif fields := self._pairs_nothing_by(step_id):
                self.unpaired[step_id] = fields
            else:
                self._outputs(step_id)

    def into(self, step_id: str) -> tuple[Data, ...]:
        """How all the items of a step hold their data; a loop's are those that came to it, not those that came back."""
        return _different(way for name in self.steps[step_id].made.inputs for way in self.came.get((step_id, name), ())) or (PLAIN,)

    def _outputs(self, step_id: str) -> None:
        """What the step gives to each of its outputs."""
        one, here = self.steps[step_id], self.into(step_id)
        off, kind = is_off(one.step), one.step["type"]
        own = here if off else _after_step(one, here)  # turned off, it gives what came to each of its outputs
        for output in nodes.REGISTRY[kind].outputs_with(one.step):
            side = None if off else SIDES.get((kind, output))
            self.gives[step_id, output] = self.came.get((step_id, side), ()) if side else OF_BOTH.get((kind, output), own)
        self.gives[step_id, "error"] = _different(way.with_fields(("error",), {}, {}) for way in here)

    def _pairs_nothing_by(self, step_id: str) -> list[str]:
        """The fields a step pairs two inputs by that are not in one place in both."""
        one = self.steps[step_id].step
        given = one["params"].get(PAIRS_BY[one["type"]]) if one["type"] in PAIRS_BY and not is_off(one) else None
        if not given or "{{" in given:
            return []
        ways = [way for side in ("a", "b") for way in self.came.get((step_id, side), ())]
        return [name for name in names(given) if len({way.place(name.split(".")) for way in ways}) > 1]

    def by_name(self, step_id: str, reader: str) -> tuple[Data, ...]:
        """How the items the step `reader` reads by the name of another hold their data (engine/items.py: by_name): a loop's are
        its batch for the steps in it, its Done for all others."""
        one = self.steps[step_id].step
        if one["type"] == loops.LOOP:
            outputs = (loops.BATCH if reader in self.bodies[step_id] else loops.DONE,)
        else:
            outputs = nodes.REGISTRY[one["type"]].outputs_with(one)
        return _different(way for output in outputs for way in self.gives.get((step_id, output), ())) or (PLAIN,)


def _parsed(written: str | None) -> Place:
    """A place as Made writes it: "to.0.address", an expression behind "=", or none."""
    if written is None:
        return None
    if written.startswith("="):
        return written[1:]
    return tuple(int(part) if re.fullmatch("[0-9]{1,9}", part) else part for part in written.split("."))


def _after_step(one: Step, here: tuple[Data, ...]) -> tuple[Data, ...]:
    """How the items a step gives hold their data: those it got (`here`) with what it added to them, or items of its own."""
    made = one.made
    names = {theirs: _parsed(written) for theirs, written in made.names.items()}
    if one.step["settings"].get("on_error") == "continue":  # n8n's item holds the error of one that failed, ours does not
        names["error"] = None
    left = (one.title,) if made.more else ()
    if made.adds is not None:
        added = (way.with_fields(made.adds, names, made.files) for way in here)
        return _different(replace(way, more=(*way.more, *left)) for way in added)
    if made.keys:  # one name each, whatever dots are in it
        names |= {theirs: (name,) for theirs, name in made.keys(Items(here, Said()).path).items() if "{{" not in theirs}
    return (Data(_parsed(made.within) or (), names, made.files, left),)


def adjust(steps: list[Step], edges: list[Edge], last: dict[str, str]) -> dict[str, list[str]]:
    """The steps' params, changed in place; and the steps that would pair the items of two inputs by a field that is not in one
    place in both: their ids and those fields. `last`: n8n's name of a node -> the id of the step that gives its items."""
    by_id = {one.step["id"]: one for one in steps}
    trace = _Trace(by_id, edges)

    def named(reader: str, theirs: str) -> tuple[str, tuple[Data, ...]]:
        """(the name here of a step the step `reader` reads by n8n's name, how the items it gets so hold their data)."""
        if (step_id := last.get(theirs)) is None:
            return theirs, (PLAIN,)
        return by_id[step_id].step["name"], trace.by_name(step_id, reader)

    for step_id, one in by_id.items():
        if one.step["type"] in UNTOUCHED or step_id in trace.unpaired:
            continue
        here = Items(trace.into(step_id), one.said)
        one.step["params"] = over_texts(one.step["params"], partial(_in_text, here=here, named=partial(named, step_id)))
        _rename_in_settings(one, here)
        _say_whole_item(one, here)
    return trace.unpaired
