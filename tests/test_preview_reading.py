# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a preview reads of a run, and how much of the server that takes (security review before 1.3.2): the batches of loops, each item's own
source, and a bound for a large run. What is said is what the run gave, or that its records do not say it."""
from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import select

from flowyard.engine import links, loops
from flowyard.models import ExecutionStep, Workflow, utcnow
from flowyard.runs import given, preview, records, service
from tests._engine import definition, edge, fields, node
from tests._world import sign_in
from tests.test_expression_preview import several, world  # noqa: F401
from tests.test_run_to_a_step import run_now

START = [node("m", "manualTrigger", "Start"), node("n", "set", "Named", fields(("kk", "{{ json.k }}")), 100)]
ODD = {"conditions": [{"left": "{{ json.k % 2 }}", "operator": "equals", "right": "1"}], "combine": "all"}


def back(source, loop, output="main"):
    return {**edge(source, loop, output), "input": "back"}


def ask(name, text, x=600):
    return node(name, "set", name, fields(("said", text)), x, settings={"on_error": "error_output"})


def ran(client, people, where, flow, count):
    with client.app.state.database.session() as db:
        run_id = records.create(db, workflow=db.get(Workflow, where), environment="uat", trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=None,
                                triggered_by=people["mia"].id, start_items=[{"json": {"k": number + 1}} for number in range(count)]).id
    assert run_now(client, run_id)[0] == "success"
    return run_id


def of_each(client, where, run_id, name, text):
    """([what the run gave each item, None where it failed], [what is said of each: "untold", or None for a mistake])."""
    with client.app.state.database.session() as db:
        step = db.scalar(select(ExecutionStep).where(ExecutionStep.execution_id == run_id, ExecutionStep.node_id == name))
        gave = {number: str(one["json"].get("said")) for one, number in zip(step.outputs["main"], numbers_of(step), strict=True)}
        count = step.input_count
    said = [several(client, where, [text], run_id, name, item=at).json()["results"][0] for at in range(count)]
    return [gave.get(at) for at in range(count)], ["untold" if one.get("untold") else one["result"] for one in said]


def numbers_of(step):
    kept = (step.made_of or {}).get("main") or []
    return range(len(step.outputs["main"])) if kept == links.EACH else kept


def met(client, where, run_id, name, text, right):
    answer = several(client, where, [], run_id, name, conditions=[{"left": text, "operator": "equals", "right": right}]).json()["conditions"][0]
    return answer["met"], answer["failed"]


@pytest.fixture
def mia(world):  # noqa: F811
    client, people, ids, _run_id = world
    sign_in(client, people["mia"])
    return client, people, ids["Invoices"]


def test_the_items_of_two_branches_are_known_in_the_loop_they_lead_into(mia):
    """The loop's own times, its batches, were taken for a step that ran again: nothing in it or behind it knew where it came from."""
    client, people, where = mia
    text = "{{ origin['Named'].k }}"
    flow = definition([*START, node("i", "if", "If", ODD, 150), node("e", "loop", "Each", {"batch_size": 3}, 200), ask("inside", text, 300), ask("behind", text, 400)],
                      [edge("m", "n"), edge("n", "i"), edge("i", "e", "true"), edge("i", "e", "false"), edge("e", "inside", "batch"), back("inside", "e"), edge("e", "behind", "done")])
    run_id = ran(client, people, where, flow, 7)
    for name in ("inside", "behind"):
        assert of_each(client, where, run_id, name, text) == (["1", "3", "5", "7", "2", "4", "6"],) * 2, name
        assert met(client, where, run_id, name, text, "3") == (1, 0)


def test_a_later_step_of_the_loop_gave_what_it_did_in_the_batch_before(mia):
    client, people, where = mia
    text = "{{ steps['Later'] | length }}"
    flow = definition([*START, node("e", "loop", "Each", {"batch_size": 2}, 200), ask("q", text, 300), node("l", "set", "Later", fields(("x", "1")), 9000)],
                      [edge("m", "n"), edge("n", "e"), edge("e", "q", "batch"), edge("q", "l"), back("l", "e")])
    run_id = ran(client, people, where, flow, 6)
    assert met(client, where, run_id, "q", text, "2") == (None, None)  # 4 of 6 in the run
    assert met(client, where, run_id, "q", "{{ steps['Named'] | length }}", "6") == (6, 0)


def test_the_same_item_twice_in_a_loop_is_of_no_batch_anybody_knows(mia):
    client, people, where = mia
    text = "{{ index }} of {{ items | length }}"
    off = {"disabled": True}
    flow = definition([*START, node("i", "if", "Off", ODD, 200, settings=off), node("o", "set", "Off too", fields(("z", "1")), 250, settings=off), node("e", "loop", "Each", {"batch_size": 2}, 300), node("s", "set", "In", fields(("x", "1")), 400), ask("q", text)],
                      [edge("m", "n"), edge("n", "i"), edge("i", "o", "true"), edge("i", "o", "false"), edge("o", "e"), edge("e", "s", "batch"), back("s", "e"), edge("s", "q")])
    run_id = ran(client, people, where, flow, 3)
    assert met(client, where, run_id, "q", "{{ index }}", "0") == (None, None)


def test_equal_data_of_two_branches_are_not_taken_for_each_other(mia):
    """In a loop in a loop nobody can tell the order in which two branches gave: an item with the same data stood for another one."""
    client, people, where = mia
    same, text = {**fields(("status", "ok")), "keep_others": False}, "{{ origin['Named'].k }}"
    flow = definition([*START, node("e", "loop", "Outer", {"batch_size": 4}, 200), node("g", "loop", "Inner", {"batch_size": 2}, 300), node("i", "if", "If", ODD, 400), node("a", "set", "A", same, 500), node("b", "set", "B", same, 500, 100), ask("q", text)],
                      [edge("m", "n"), edge("n", "e"), edge("e", "g", "batch"), edge("g", "i", "batch"), edge("i", "a", "true"), edge("i", "b", "false"), edge("a", "q"), edge("b", "q"), back("q", "g"), back("g", "e", "done")])
    gave, said = of_each(client, where, ran(client, people, where, flow, 8), "q", text)
    assert gave == [str(number + 1) for number in range(8)] and set(said) == {"untold"}


def test_a_name_behind_braces_in_a_text_is_read_too(mia):
    client, people, where = mia
    flow = definition([*START, node("e", "loop", "Outer", {"batch_size": 4}, 200), node("g", "loop", "Inner", {"batch_size": 2}, 300), ask("q", "{{ index }}")],
                      [edge("m", "n"), edge("n", "e"), edge("e", "g", "batch"), edge("g", "q", "batch"), back("q", "g"), back("g", "e", "done")])
    run_id = ran(client, people, where, flow, 8)
    for text in ("{{ '}}' ~ index }}", '{{ "a}}" ~ steps["Inner"] | length }}', "{{ {'a': {'b': 1}} ~ index }}"):
        assert met(client, where, run_id, "q", text, "}}0") == (None, None), text
    for text in ("{{ '{{ index }}' ~ json.k }}", "index {{ json.k }} items {{ json.index }}"):  # a word in a text is no question
        assert met(client, where, run_id, "q", text, "x") == (0, 0), text


def test_from_behind_a_loop_its_steps_are_not_called_impossible(mia):
    """With one batch the run knows them, with more those of the last one: a field clicked there was written as the first item's, for all."""
    client, people, where = mia
    text = "{{ origin['Price'].k }}"
    flow = definition([node("m", "manualTrigger", "Start"), node("e", "loop", "Each", {"batch_size": 10}, 200), node("p", "set", "Price", fields(("p", "1")), 300), ask("q", text, 400)],
                      [edge("m", "e"), edge("e", "p", "batch"), back("p", "e"), edge("e", "q", "done")])
    gave, said = of_each(client, where, ran(client, people, where, flow, 3), "q", text)
    assert gave == ["1", "2", "3"] and set(said) == {"untold"}


# --- how much of the server it takes --------------------------------------------------------------------------------------

def _large(client, people, where, flow, items, batch=10):
    """A run of the flow whose every step kept `items` items, made of those before it."""
    data = [{"json": {"k": number}} for number in range(items)]
    with client.app.state.database.session() as db:
        run_id = records.create(db, workflow=db.get(Workflow, where), environment="uat", trigger_type="manualTrigger", start_node_id="m", definition=flow, version_number=None, triggered_by=people["mia"].id).id
        for position, one in enumerate(flow["nodes"]):
            outputs = {"batch": data, "done": data} if one["type"] == "loop" else {"main": data}
            count = items if position else 0
            records.add_step(db, run_id, {"position": position, "node_id": one["id"], "node_name": one["name"], "node_type": one["type"], "status": "success", "started_at": utcnow(), "finished_at": utcnow(), "duration_ms": 1,
                                          "input": data if position else [], "input_count": count, "input_shown": count, "outputs": outputs, "output_counts": dict.fromkeys(outputs, items), "outputs_shown": dict.fromkeys(outputs, items),
                                          "error": None, "times": items // batch if position else 1, "made_of": None if not position else {"batch": "==", "done": "="} if one["type"] == "loop" else {"main": "="}})
    return run_id


def _in_a_row(steps):
    nodes = [node("m", "manualTrigger", "Start"), node("e", "loop", "Each", {"batch_size": 10}, 100), *(node(f"s{at}", "set", f"S{at}", None, 200 + at) for at in range(steps))]
    return definition(nodes, [edge("m", "e"), edge("e", "s0", "batch"), *(edge(f"s{at}", f"s{at + 1}") for at in range(steps - 1)), back(f"s{steps - 1}", "e")])


def test_the_way_an_item_came_is_gone_once(mia, monkeypatch):
    """For each step of a loop it was gone from its start again: sixty steps of 5,000 items took 7 seconds, a hundred and fifty half a minute."""
    client, people, where = mia
    run_id = _large(client, people, where, _in_a_row(30), 100)
    asked, real = [0], links._above
    monkeypatch.setattr(links, "_above", lambda one: asked.__setitem__(0, asked[0] + 1) or real(one))
    said = several(client, where, ["{{ index }} {{ steps['S0'] | length }}"], run_id, "s29", item=99).json()["results"][0]
    assert said["result"] == "9 10" and asked[0] < 4 * 30 * 100


def test_the_loops_of_a_workflow_are_worked_out_once(mia, monkeypatch):
    client, people, where = mia
    nodes, edges, before = list(START), [edge("m", "n")], ("n", "main")
    for at in range(8):
        nodes += [node(f"l{at}", "loop", f"Loop {at}", {"batch_size": 1}, 200 + 100 * at), node(f"j{at}", "merge", f"Merge {at}", {"mode": "position", "unpaired": "both"}, 250 + 100 * at)]
        edges += [edge(before[0], f"l{at}", before[1]), {**edge(f"l{at}", f"j{at}", "batch"), "input": "a"}, {**edge(f"l{at}", f"j{at}", "batch"), "input": "b"}, back(f"j{at}", f"l{at}")]
        before = (f"l{at}", "done")
    run_id = ran(client, people, where, definition([*nodes, ask("q", "{{ index }}", 2000)], [*edges, edge(before[0], "q", before[1])]), 2)
    asked, real = [0], loops.body
    monkeypatch.setattr(loops, "body", lambda *more: asked.__setitem__(0, asked[0] + 1) or real(*more))
    assert several(client, where, ["{{ index }}"], run_id, "q", item=1).json()["results"][0]["result"] == "1" and asked[0] == 8


def test_a_run_is_read_for_one_preview_of_a_person_at_a_time_and_no_connection_waits(mia, monkeypatch):
    client, people, where = mia
    database = client.app.state.database
    run_id = _large(client, people, where, _in_a_row(2), 20)
    at_once, most, lent, lock, real = [0], [0], [], threading.Lock(), given.linked

    def slow(*more):
        with lock:
            at_once[0] += 1
            most[0] = max(most[0], at_once[0])
            lent.append(database.engine.pool.checkedout() if hasattr(database.engine.pool, "checkedout") else 0)
        time.sleep(0.05)
        try:
            return real(*more)
        finally:
            with lock:
                at_once[0] -= 1

    monkeypatch.setattr(given, "linked", slow)
    answers = []

    def one():
        with database.session() as db:
            answers.append(preview.preview(db, people["mia"], where, value="{{ index }}", run_id=run_id, node_id="s1")["result"])

    threads = [threading.Thread(target=one) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert answers == ["0"] * 4 and most[0] == 1 and lent == [0] * 4


def test_a_run_of_too_much_data_is_not_read(mia, monkeypatch):
    """Five hundred steps may keep a megabyte each, and more where an admin allows it: read at once they take all the memory."""
    client, people, where = mia
    run_id = _large(client, people, where, _in_a_row(6), 200)
    monkeypatch.setattr(given, "MOST_READ", 20_000)
    refused = several(client, where, ["{{ origin['S0'].k }}"], run_id, "s5")
    assert refused.status_code == 422 and "keeps too much data" in refused.json()["problems"][0]["message"]
    assert several(client, where, ["{{ json.k }}"], run_id, "s5").json()["results"][0]["result"] == "0"
    # only what is asked for is read: outside of a loop one step by its name
    flow = definition([node("m", "manualTrigger", "Start"), *(node(f"s{at}", "set", f"S{at}", None, 200 + at) for at in range(6))], [edge("m", "s0"), *(edge(f"s{at}", f"s{at + 1}") for at in range(5))])
    run_id = _large(client, people, where, flow, 200, batch=200)
    assert several(client, where, ["{{ steps['S0'] | length }}"], run_id, "s5").json()["results"][0]["result"] == "200"
    assert several(client, where, ["{{ steps | length }}"], run_id, "s5").status_code == 422
    monkeypatch.setattr(given, "MOST_READ", 10**9)
    assert several(client, where, ["{{ steps | length }}"], run_id, "s5").status_code == 200
    monkeypatch.setattr(given, "MOST_ITEMS", 999)  # of small items the objects take more than their letters
    assert several(client, where, ["{{ steps | length }}"], run_id, "s5").status_code == 422


def test_a_run_s_page_does_not_read_which_items_came_of_which(mia):
    """Of a loop's step they are forty thousand numbers, and the page asks for the steps every second."""
    client, people, where = mia
    run_id = _large(client, people, where, _in_a_row(1), 20)
    with client.app.state.database.session() as db:
        assert all("made_of" not in one.__dict__ and "outputs" not in one.__dict__ for one in service.steps(db, run_id))
