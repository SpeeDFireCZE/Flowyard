# SPDX-License-Identifier: AGPL-3.0-or-later
"""`origin["Orders"]` in an expression: the item of the step Orders this one was made of, whatever steps stand between
(plan 89, task 8). steps["Orders"][0] is the first one for every item: a workflow from n8n wrote each customer the name of
the first."""
from __future__ import annotations

import copy
import gc
import itertools
import json
import time
from typing import Any, ClassVar

import pytest

from flowyard import nodes
from flowyard.engine import WaitForAnswer, items, links, walk
from flowyard.nodes.base import NodeType
from tests._engine import context, definition, edge, fields, node
from tests._speed import slower
from tests.test_run_to_a_step import run_now, start

PEOPLE = [{"id": 1, "name": "Ada"}, {"id": 2, "name": "Bob"}, {"id": 3, "name": "Cyd"}]
READS = fields(("who", '{{ origin["People"].name }}'))


def split(id_, name, x=100):
    """A step that gives an item for each of json.all."""
    return node(id_, "splitOut", name, {"field": "all"}, x)


def ran(flow, first=({"all": PEOPLE},), **more):
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": one} for one in first], context=context(), on_step=records.append, **more)
    return outcome, {record.node_name: record for record in records}


def said(records, name="Say", output="main"):
    return [one["json"].get("who") for one in records[name].outputs[output]]


def through(*steps, edges=None, first=({"all": PEOPLE},), packages=None):
    """What Say reads behind `steps`, one behind the other behind People."""
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), *steps, node("say", "set", "Say", READS, 900)]
    flow = definition(line, edges or [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    if packages:
        flow["packages"] = packages
    outcome, records = ran(flow, first)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    return said(records)


NEW = {**fields(("n", "{{ json.id }}")), "keep_others": False}  # an item of its own


def only_odd(id_="f", name="Odd", x=200):
    return node(id_, "filter", name, {"conditions": [{"left": "{{ json.id or json.n }}", "operator": "not_equals", "right": "2"}]}, x)


# --- the walk ---------------------------------------------------------------------------------------------------------

def test_each_item_reads_the_one_it_was_made_of():
    assert through(node("a", "set", "New", NEW, 200)) == ["Ada", "Bob", "Cyd"]
    assert through(only_odd(), node("a", "set", "New", NEW, 300)) == ["Ada", "Cyd"]
    assert through(node("a", "set", "New", NEW, 200), only_odd(x=300)) == ["Ada", "Cyd"]


def test_an_order_changed_and_items_made_many_of_one():
    order = {"order": [{"field": "id", "direction": "desc"}]}
    assert through(node("s", "sort", "Turned", order, 200), node("a", "set", "New", NEW, 300)) == ["Cyd", "Bob", "Ada"]
    many = node("l", "set", "Lists", fields(("all", "{{ [json.id, json.id] }}")), 200)
    assert through(many, split("o", "Out", 300)) == ["Ada", "Ada", "Bob", "Bob", "Cyd", "Cyd"]
    assert through(node("l", "limit", "Last", {"count": 1, "keep": "last"}, 200)) == ["Cyd"]


def test_two_branches_joined_come_of_one_item():
    steps = [node("a", "set", "A", NEW, 200), node("b", "set", "B", NEW, 200, 100), node("j", "merge", "Both", {"mode": "position"}, 400)]
    line = [edge("m", "p"), edge("p", "a"), edge("p", "b"), {**edge("a", "j"), "input": "a"}, {**edge("b", "j"), "input": "b"}, edge("j", "say")]
    assert through(*steps, edges=line) == ["Ada", "Bob", "Cyd"]
    steps[2] = node("j", "merge", "Both", {"mode": "append"}, 400)
    assert through(*steps, edges=line) == ["Ada", "Bob", "Cyd"] * 2
    steps[1:] = [only_odd("b", "B"), node("j", "merge", "Both", {"mode": "field", "field": "n"}, 400)]
    steps[1:1] = [node("c", "set", "C", NEW, 250, 100)]
    line = [edge("m", "p"), edge("p", "a"), edge("p", "c"), edge("c", "b"), {**edge("a", "j"), "input": "a"}, {**edge("b", "j"), "input": "b"}, edge("j", "say")]
    assert through(*steps, edges=line) == ["Ada", "Cyd"]


def test_two_inputs_compared_know_both():
    steps = [node("a", "set", "A", fields(("id", "{{ json.id }}"), ("x", "1")), 200), node("b", "set", "B", fields(("id", "{{ json.id }}"), ("x", "2")), 200, 100),
             node("j", "compare", "Pair", {"keys": "id"}, 400)]
    line = [edge("m", "p"), edge("p", "a"), edge("p", "b"), {**edge("a", "j"), "input": "a"}, {**edge("b", "j"), "input": "b"}, edge("j", "say", "different")]
    assert through(*steps, edges=line) == ["Ada", "Bob", "Cyd"]


def test_a_step_with_one_item_is_everybody_s():
    """A webhook's call, a form: what is put together of all the items still comes of that one."""
    whole = node("a", "aggregate", "All", {"mode": "items", "name": "rows"}, 200)
    flow = definition([node("m", "manualTrigger", "Start"), split("p", "People"), whole, node("say", "set", "Say", fields(("who", '{{ origin["Start"].shop }}')), 400)],
                      [edge("m", "p"), edge("p", "a"), edge("a", "say")])
    outcome, records = ran(flow, [{"all": PEOPLE, "shop": "Tea"}])
    assert outcome.status == "success" and said(records) == ["Tea"]


NO_ORIGIN = ("This item does not come from one item of “{step}” alone: a step between puts items together, or runs in a loop. "
             "Say which one you mean, as steps[\"{step}\"][0].")
NOT_RUN = "“{step}” gave nothing before this step: there is no item of it to read."


def test_what_nobody_can_tell_stops_the_run_in_words():
    whole = node("a", "aggregate", "All", {"mode": "items", "name": "rows"}, 200)
    flow = definition([node("m", "manualTrigger", "Start"), split("p", "People"), whole, node("say", "set", "Say", READS, 400)],
                      [edge("m", "p"), edge("p", "a"), edge("a", "say")])
    outcome, _records = ran(flow)
    assert (outcome.status, outcome.error_message, outcome.error_values) == ("error", NO_ORIGIN, {"step": "People"})
    flow["nodes"][3]["params"] = fields(("who", '{{ origin["Nobody"].name }}'))
    outcome, _records = ran(flow)
    assert (outcome.status, outcome.error_message, outcome.error_values) == ("error", NOT_RUN, {"step": "Nobody"})
    flow["nodes"][3]["params"] = fields(("who", '{{ origin["People"].name or "nobody" }}'))
    assert ran(flow)[0].status == "error"


def test_an_item_that_failed_and_a_step_turned_off():
    failing = fields(("x", "{{ 1 / (json.id - 2) }}"))
    steps = [node("a", "set", "New", failing, 200, settings={"on_error": "error_output"})]
    line = [edge("m", "p"), edge("p", "a"), edge("a", "say", "error")]
    assert through(*steps, edges=line) == ["Bob"]
    steps[0]["settings"] = {"on_error": "continue"}
    assert through(*steps) == ["Ada", "Bob", "Cyd"]
    steps[0]["settings"] = {"disabled": True}
    assert through(*steps) == ["Ada", "Bob", "Cyd"]


def looped(batch, *inside, behind=READS):
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), node("l", "loop", "Each", {"batch_size": batch}, 200), *inside,
            node("say", "set", "Say", behind, 900)]
    ways = [edge("m", "p"), edge("p", "l"), edge("l", inside[0]["id"], "batch"), *(edge(one["id"], other["id"]) for one, other in zip(inside, inside[1:])),
            {**edge(inside[-1]["id"], "l"), "input": "back"}, edge("l", "say", "done")]
    return definition(line, ways)


def test_in_a_loop_and_behind_it():
    inside = [node("a", "set", "New", NEW, 300), node("b", "set", "Who", READS, 400)]
    for batch in (1, 2, 5):
        outcome, records = ran(looped(batch, *inside))
        assert outcome.status == "success", outcome.error_values
        assert said(records, "Who") == said(records) == ["Ada", "Bob", "Cyd"]
        of_the_batch = [inside[0], node("b", "set", "Who", fields(("who", '{{ origin["Each"].name }}')), 400)]
        outcome, records = ran(looped(batch, *of_the_batch, behind=fields(("who", '{{ origin["Each"].who }}'))))
        assert outcome.status == "success" and said(records, "Who") == said(records) == ["Ada", "Bob", "Cyd"]


def test_a_step_of_a_loop_that_ended_is_nobody_s():
    """Its data are those of the last batch: with one item in it, every item read that one."""
    inside = [node("a", "set", "New", NEW, 300), node("b", "set", "Other", NEW, 400)]
    outcome, _records = ran(looped(1, *inside, behind=fields(("who", '{{ origin["New"].n }}'))))
    assert (outcome.status, outcome.error_message) == ("error", NO_ORIGIN)
    outcome, _records = ran(looped(1, *inside, behind=fields(("who", '{{ steps["New"][0].n }}'))))
    assert outcome.status == "success"


def test_a_loop_in_a_loop_starts_afresh():
    inner = [node("m", "manualTrigger", "Start"), split("p", "People"), node("l", "loop", "Each", {"batch_size": 1}, 200),
             node("a", "set", "New", NEW, 300), node("i", "loop", "Inner", {"batch_size": 1}, 400), node("b", "set", "In", fields(("n", '{{ origin["New"].n }}')), 500),
             node("c", "set", "Behind", fields(("n", '{{ origin["Inner"].n }}'), ("who", '{{ origin["People"].name }}')), 600), node("say", "set", "Say", READS, 900)]
    ways = [edge("m", "p"), edge("p", "l"), edge("l", "a", "batch"), edge("a", "i"), edge("i", "b", "batch"), {**edge("b", "i"), "input": "back"},
            edge("i", "c", "done"), {**edge("c", "l"), "input": "back"}, edge("l", "say", "done")]
    outcome, records = ran(definition(inner, ways))
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert said(records, "Behind") == said(records) == ["Ada", "Bob", "Cyd"]


def test_a_step_later_in_the_batch_has_nothing_of_this_batch_yet():
    inside = [node("a", "set", "First", fields(("who", '{{ origin["Later"].n if index > 5 else "x" }}')), 300), node("b", "set", "Later", NEW, 400)]
    assert ran(looped(1, *inside))[0].status == "success"
    inside[0] = node("a", "set", "First", fields(("who", '{{ steps["Later"] | length and origin["Later"].n }}')), 300)
    outcome, _records = ran(looped(1, *inside))
    assert (outcome.status, outcome.error_message) == ("error", NO_ORIGIN)


def test_through_a_package_and_in_it():
    inside = [{**node("i", "packageInput", "In", None, 200), "package": "k"}, {**node("a", "set", "New", fields(("who", '{{ origin["People"].name }}')), 300), "package": "k"},
              {**node("o", "packageOutput", "Out", None, 400), "package": "k"}]
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), *inside, node("r", "runPackage", "Run", {"package": "k"}, 600), node("say", "set", "Say", READS, 900)]
    flow = definition(line, [edge("m", "p"), edge("p", "r"), edge("i", "a"), edge("a", "o"), edge("r", "say")])
    flow["packages"] = [{"id": "k", "name": "Mine"}]
    outcome, records = ran(flow)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert said(records, "New") == said(records) == ["Ada", "Bob", "Cyd"]


def test_what_the_batches_gave_goes_with_them():
    """The items that come back hold those they were made of: never the answers of ten thousand calls between."""
    count, calls = [], itertools.count()

    class Counts(NodeType):
        type = "testCounts"
        label = description = "Counts"
        group = "logic"
        params: ClassVar[list[dict[str, Any]]] = []

        @classmethod
        def run_item(cls, ctx, index, item):
            if next(calls) in (2, 299):  # in the whole suite the process holds millions of objects: each look at them takes its time
                gc.collect()
                count.append(sum(isinstance(one, items.Linked) for one in gc.get_objects()))
            return {"main": [item]}

    nodes.REGISTRY["testCounts"] = Counts
    try:
        inside = [node("a", "set", "New", NEW, 300), node("b", "testCounts", "Counts", None, 400), node("c", "set", "More", NEW, 500)]
        outcome, _records = ran(looped(1, *inside), [{"all": [{"id": number} for number in range(300)]}])
    finally:
        del nodes.REGISTRY["testCounts"]
    assert outcome.status == "success" and count[1] - count[0] < 2 * 300 + 50, count


def test_ten_thousand_items_take_no_time():
    many = [{"id": number, "name": str(number)} for number in range(10_000)]
    began = time.monotonic()
    assert through(node("a", "set", "New", NEW, 200), only_odd(x=300), first=({"all": many},)) == [str(number) for number in range(10_000) if number != 2]
    assert time.monotonic() - began < 20 * slower()


# --- kept for later -----------------------------------------------------------------------------------------------------

class _Asks(NodeType):
    type = "testAsks"
    label = description = "Asks"
    group = "logic"
    params: ClassVar[list[dict[str, Any]]] = []

    @staticmethod
    def run_batch(ctx):
        if ctx.wake is None:
            raise WaitForAnswer()
        return {"main": list(ctx.items)}


def test_a_run_that_waited_still_knows(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), node("a", "set", "New", NEW, 200), only_odd(x=300), node("q", "testAsks", "Ask", None, 400),
            node("say", "set", "Say", READS, 900)]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    outcome, _records = ran(flow)
    assert outcome.status == "waiting"
    paused = json.loads(json.dumps(outcome.paused))
    outcome, records = ran(flow, resume={"paused": paused, "wake": {"reason": "answered"}})
    assert outcome.status == "success" and said(records) == ["Ada", "Cyd"]
    old = {name: value for name, value in paused.items() if name != "made_of"}  # it waits since before this version
    outcome, _records = ran(flow, resume={"paused": old, "wake": {"reason": "answered"}})
    assert (outcome.status, outcome.error_message) == ("error", NO_ORIGIN)


def test_a_run_that_waited_behind_a_loop(monkeypatch):
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    flow = looped(2, node("a", "set", "New", NEW, 300))
    flow["nodes"][-1:-1] = [node("q", "testAsks", "Ask", None, 800)]
    flow["edges"][-1:] = [edge("l", "q", "done"), edge("q", "say")]
    outcome, _records = ran(flow)
    resume = {"paused": json.loads(json.dumps(outcome.paused)), "wake": {"reason": "answered"}}
    outcome, records = ran(flow, resume=resume)
    assert outcome.status == "success" and said(records) == ["Ada", "Bob", "Cyd"]
    flow["nodes"][-1]["params"] = fields(("who", '{{ origin["New"].n }}'))
    assert ran(flow, resume=copy.deepcopy(resume))[0].error_message == NO_ORIGIN


@pytest.mark.parametrize("beside", [node("o", "noOp", "Beside", None, 200, 100, settings={"disabled": True}), node("o", "loop", "Beside", {"batch_size": 2}, 200, 100)])
def test_a_step_that_gives_on_the_very_items_after_a_pause_and_from_the_last_run(monkeypatch, beside):
    """One turned off, or a loop, beside the way: its items are the ones that came, so they were found; not once they were read back."""
    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), beside, node("a", "set", "New", NEW, 300), node("q", "testAsks", "Ask", None, 400), node("say", "set", "Say", fields(("who", '{{ origin["Beside"].name }}')), 900)]
    flow = definition(line, [edge("m", "p"), edge("p", "o"), edge("p", "a"), edge("a", "q"), edge("q", "say")])
    outcome, before = ran(flow)
    outcome, records = ran(flow, resume={"paused": json.loads(json.dumps(outcome.paused)), "wake": {"reason": "answered"}})
    assert outcome.status == "success" and said(records) == ["Ada", "Bob", "Cyd"]
    line[4]["type"] = "noOp"
    outcome, records = ran(flow)
    assert outcome.status == "success" and said(records) == ["Ada", "Bob", "Cyd"]
    reuse = {step["id"]: json.loads(json.dumps({"input": record.input, "outputs": record.outputs, "status": record.status, "made_of": record.made_of}))
             for step in line[:-1] for record in [before.get(step["name"]) or records[step["name"]]]}
    outcome, records = ran(flow, reuse=reuse)
    assert outcome.status == "success" and said(records) == ["Ada", "Bob", "Cyd"]


def test_the_very_items_in_any_order_are_the_very_items_again():
    """What comes back into a loop by two ways: some of them twice, one made of another beside them."""
    given = [items.Linked({"json": {"n": number}}) for number in range(3)]
    new = items.Linked({"json": {"n": 9}}, of=given[1])
    both = items.Linked({"json": {"n": 8}}, of=(given[0], given[2]))
    outputs = {"some": [given[2], new, given[0], given[2]], "all": list(given), "both": [both], "none": []}
    kept = json.loads(json.dumps(links.numbers(outputs, given)))
    back = links.again(json.loads(json.dumps(outputs)), given, kept)
    assert [one is other for one, other in zip(back["some"], outputs["some"])] == [True, False, True, True] and back["some"][1].of is given[1]
    assert all(one is other for one, other in zip(back["all"], given, strict=True)) and back["both"][0].of == (given[0], given[2]) and back["none"] == []
    cut = links.again({"some": [{"json": {"n": 2}}]}, given[:1], kept)  # the record holds a part of them, the step before gave fewer
    assert cut["some"][0]["json"] == {"n": 2} and cut["some"][0].of is None


@pytest.mark.parametrize(("kind", "params", "gives"), [
    ("compare", {"keys": "n"}, {"same": [1, 2], "different": [], "only_a": [], "only_b": [1, 2]}), ("merge", {"mode": "field", "field": "n", "unpaired": "both"}, {"main": [1, 2, 1, 2]}),
    ("merge", {"mode": "field", "field": "n", "unpaired": "both", "matches": "all"}, {"main": [1, 1, 2, 2]})])
@pytest.mark.parametrize("settings", [{}, {"disabled": True}])
def test_an_item_that_comes_twice_is_two(kind, params, gives, settings):
    """By two ways into B, one through a step turned off: the very same item. Met once, both were met."""
    line = [node("m", "manualTrigger", "Start"), node("off", "noOp", "Off", None, 50, settings=settings), node("j", kind, "Join", params, 100)]
    flow = definition(line, [edge("m", "off"), {**edge("m", "j"), "input": "a"}, {**edge("m", "j"), "input": "b"}, {**edge("off", "j"), "input": "b"}])
    _outcome, records = ran(flow, [{"n": 1}, {"n": 2}])
    assert {name: [one["json"]["n"] for one in items] for name, items in records["Join"].outputs.items()} == gives


def test_a_record_says_of_which_items_its_own_were_made():
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), node("a", "set", "New", NEW, 200), only_odd(x=300), node("w", "aggregate", "All", {"mode": "items", "name": "rows"}, 400)]
    _outcome, records = ran(definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])]))
    assert [records[name].made_of for name in ("Start", "People", "New", "Odd", "All")] == [None, {"main": [0, 0, 0]}, {"main": "="}, {"main": [0, 2]}, {"main": [None]}]
    line[2]["settings"] = {"disabled": True}
    _outcome, records = ran(definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])]))
    assert records["New"].made_of == {"main": "=="}


@pytest.mark.parametrize("made_of", [{"main": [0, 2]}, None])
def test_data_taken_from_the_last_run_still_know(made_of):
    """Run this step: the steps before it gave their data without running. A record of an older run, and pinned data, say
    nothing: as many items as came are each of the one with its number, any other number is nobody's."""
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), only_odd(), node("a", "set", "New", NEW, 300), node("say", "set", "Say", READS, 900)]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    outcome, records = ran(flow)
    reuse = {step["id"]: {"input": json.loads(json.dumps(records[step["name"]].input)), "outputs": json.loads(json.dumps(records[step["name"]].outputs)),
                          "status": "success", "made_of": records[step["name"]].made_of} for step in line[:-1]}
    reuse["f"]["made_of"] = made_of
    outcome, again = ran(flow, stop_at="say", reuse=reuse)
    assert again["New"].reused and again["New"].made_of == {"main": "="}
    if made_of:
        assert outcome.status == "success" and said(again) == ["Ada", "Cyd"]
    else:
        assert (outcome.status, outcome.error_message) == ("error", NO_ORIGIN)


@pytest.mark.parametrize(("pinned", "who"), [([7, 8, 9], ["Ada", "Bob", "Cyd"]), ([7], None)])
def test_pinned_data_come_of_the_items_with_their_numbers(pinned, who):
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), node("a", "set", "New", NEW, 300), node("say", "set", "Say", READS, 900)]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    outcome, records = ran(flow, reuse={"a": {"outputs": {"main": [{"json": {"n": one}} for one in pinned]}}})
    assert said(records) == who if who else (outcome.status, outcome.error_message) == ("error", NO_ORIGIN)


# --- an expression ----------------------------------------------------------------------------------------------------

def test_what_an_expression_may_do_with_it():
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), node("a", "set", "New", NEW, 200),
            node("say", "set", "Say", fields(("a", '{{ origin.People.name ~ origin.get("People").id }}'), ("b", '{{ origin["People"] }}'), ("c", '{{ origin["New"].n }}'),
                                             ("d", '{{ origin | list }}'), ("e", '{{ origin["Peo" ~ "ple"]["name"] | upper }}')), 900)]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    outcome, records = ran(flow)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert records["Say"].outputs["main"][1]["json"] == {"a": "Bob2", "b": {"id": 2, "name": "Bob"}, "c": 2, "d": ["Start", "People", "New"], "e": "BOB", "n": 2}
    for odd in ("{{ origin._item }}", "{{ origin._steps }}", "{{ origin.__class__ }}"):
        flow["nodes"][3]["params"] = fields(("a", odd))
        assert ran(flow)[0].status == "error", odd


# --- a run of the server ------------------------------------------------------------------------------------------------

def test_run_this_step_knows_what_the_last_run_kept(world):
    """The steps before it give the last run's data without running; the one tried out reads each item its own."""
    client, people, ids = world
    rows = "{{ [{'id': 1, 'name': 'Ada'}, {'id': 2, 'name': 'Bob'}, {'id': 3, 'name': 'Cyd'}] }}"
    line = [node("m", "manualTrigger", "Start"), node("l", "set", "List", fields(("all", rows)), 50), split("p", "People"), only_odd(), node("a", "set", "New", NEW, 300),
            node("say", "set", "Say", READS, 900)]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="a")
    assert run_now(client, first)[0] == "success"
    status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], flow, stop_at="say", reuse_run=first))
    assert status == "success" and steps["a"][0] and [one["json"]["who"] for one in steps["say"][1]["main"]] == ["Ada", "Cyd"]


def test_connections_in_another_order_are_no_data_of_the_last_run(world):
    """The items come in the order of the connections: taken with the older order, an item was made of another one."""
    client, people, ids = world
    line = [node("m", "manualTrigger", "Start"), node("a", "set", "A", fields(("who", "a")), 100), node("b", "set", "B", fields(("who", "b")), 100, 100),
            node("j", "set", "Joined", {**fields(("n", "1")), "keep_others": False}, 200), node("say", "set", "Say", fields(("got", '{{ origin["A"].who if index == 0 else origin["B"].who }}')), 300)]
    into = [edge("a", "j"), edge("b", "j")]
    flow = definition(line, [edge("m", "a"), edge("m", "b"), *into, edge("j", "say")])
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="j")
    assert run_now(client, first)[0] == "success"
    again = start(client, people["mia"], ids["Invoices"], flow, stop_at="say", reuse_run=first)
    status, steps = run_now(client, again)
    assert status == "success" and steps["j"][0] and [one["json"]["got"] for one in steps["say"][1]["main"]] == ["a", "b"]
    turned = definition(line, [edge("m", "a"), edge("m", "b"), *into[::-1], edge("j", "say")])
    _status, steps = run_now(client, start(client, people["mia"], ids["Invoices"], turned, stop_at="say", reuse_run=again))
    assert steps["b"][0] and not steps["j"][0]


def test_a_record_keeps_the_numbers_of_the_items_it_shows(monkeypatch):
    line = [node("m", "manualTrigger", "Start"), split("p", "People"), only_odd()]
    flow = definition(line, [edge(one["id"], other["id"]) for one, other in zip(line, line[1:])])
    records = []
    many = [{"id": number, "text": "x" * 100} for number in range(3, 1000)]
    walk.run(flow, start_node_id="m", first_items=[{"json": {"all": [{"id": 2}, *many]}}], context=context(store_bytes=1500), on_step=records.append)
    shown = len(records[-1].outputs["main"])
    assert 0 < shown < 20 and records[-1].made_of == {"main": list(range(1, shown + 1))} and records[-1].output_counts == {"main": 997}
