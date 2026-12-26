# SPDX-License-Identifier: AGPL-3.0-or-later
"""A run does what the canvas shows (audit of 24. 12. 2026): failed items go to a connected Error, a loop's batch reads
its own items by the loop's name, a pin holds only while it is pinned, a connection turned off leads nowhere, and a step
read by its name has the same data in a run, in a run that takes the last one's data, and in the preview."""
from __future__ import annotations

import json

import pytest

from flowyard import definitions
from flowyard.engine import StepFailed, walk
from flowyard.engine import items as item_tools
from flowyard.nodes.base import NodeType
from tests._engine import context, definition, edge, fields, node
from tests.test_packages import flow as packaged
from tests.test_run_to_a_step import run_now, start


def _run(flow, items=({"n": 1}, {"n": 2}, {"n": 3}), **more):
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": dict(one)} for one in items], context=context(),
                       on_step=records.append, **more)
    return outcome, {record.node_id: record for record in records}


def _given(record, output="main"):
    return [one["json"] for one in record.outputs[output]]


# --- the output Error ----------------------------------------------------------------------------------------------------

def _with_error(on_error="error_output"):
    bad = node("s", "set", "Divide", fields(("half", "{{ 6 // (json.n - 2) }}")), 200)
    bad["settings"] = {"on_error": on_error}
    return definition([node("m", "manualTrigger", "Start"), bad, node("ok", "noOp", "Told", None, 400),
                       node("bad", "noOp", "Failed", None, 400, 200)],
                      [edge("m", "s"), edge("s", "ok"), edge("s", "bad", "error")])


def test_failed_items_go_to_a_connected_error():
    """The check refused the connection, so a workflow from n8n with one could not be imported, saved or run."""
    assert definitions.check(_with_error(), full=True)[0] == []
    outcome, records = _run(_with_error())
    assert outcome.status == "success"
    assert [one["n"] for one in _given(records["ok"])] == [1, 3] and [one["n"] for one in _given(records["bad"])] == [2]
    said = _given(records["bad"])[0]["error"]
    assert said == {"message": "The setting “Fields” could not be worked out: Error in '{{ 6 // (json.n - 2) }}': "
                               "ZeroDivisionError: integer division or modulo by zero"}  # in words, for a mail
    taken = {"s": {"input": [], "outputs": records["s"].outputs, "status": "success"}}
    assert [one["n"] for one in _given(_run(_with_error(), reuse=taken)[1]["bad"])] == [2]  # taken data keep it


def test_a_step_without_the_output_error_has_no_such_connection_and_one_turned_off_gives_it_nothing():
    assert [one.message for one in definitions.check(_with_error("continue"), full=False)[0]] == [definitions.UNKNOWN_OUTPUT]
    off = _with_error()
    off["nodes"][1]["settings"]["disabled"] = True
    _outcome, records = _run(off)
    assert len(_given(records["ok"])) == 3 and _given(records["bad"]) == []


def test_a_workflow_from_n8n_with_a_connected_error_output_is_imported(world):
    from tests._world import API, sign_in
    from tests.test_foreign_import import _file, _node, _to

    client, people, ids = world
    sign_in(client, people["mia"])
    call = _node("Call", "httpRequest", {"method": "GET", "url": "https://api.example.com/x"}, 4.2,
                 onError="continueErrorOutput")
    ways = [[{"node": name, "type": "main", "index": 0}] for name in ("Told", "Failed")]
    file = _file([_node("Start", "manualTrigger"), call, _node("Told", "noOp"), _node("Failed", "noOp")],
                 {"Start": {"main": _to("Call")}, "Call": {"main": ways}})
    made = client.post("/api/v1/workflows/import", json={"file": file, "project_id": ids["finance"]}, headers=API)
    assert made.status_code == 201, made.text


# --- loops and pins --------------------------------------------------------------------------------------------------------

BACK = {"from": "b", "output": "main", "to": "l", "input": "back"}


def _looped(value="{{ steps['Loop'][0].n }}"):
    return definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 1}, 200),
                       node("b", "set", "Body", fields(("seen", value)), 400), node("after", "noOp", "After", None, 600)],
                      [edge("m", "l"), edge("l", "b", "batch"), BACK, edge("l", "after", "done")])


def test_a_loop_s_batch_reads_its_items_by_the_loop_s_name():
    """It was empty in the run, while the preview showed a value."""
    _outcome, records = _run(_looped())
    assert [one["seen"] for one in _given(records["after"])] == [1, 2, 3]


def test_a_pinned_loop_gives_its_data_and_a_step_pinned_in_a_batch_gives_them_once():
    pinned = {"l": {"input": [], "outputs": {"batch": [], "done": [{"json": {"pinned": 1}}]}, "times": 0}}
    _outcome, records = _run(_looped(), reuse=pinned)
    assert _given(records["after"]) == [{"pinned": 1}] and "b" not in records
    body = {"b": {"input": [], "outputs": {"main": [{"json": {"k": one}} for one in range(3)]}, "times": 0}}
    _outcome, records = _run(_looped(), reuse=body)
    assert _given(records["after"]) == [{"k": 0}, {"k": 1}, {"k": 2}]  # three batches: it was nine


def test_unpinned_data_are_not_taken_again(world):
    """A run to a step took what the last one had pinned, and nothing at all from the steps left out for the pin."""
    client, people, ids = world
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "A", fields(("a", "ran")), 200),
                       node("b", "set", "B", fields(("b", "{{ json.a }}")), 400), node("c", "set", "C", fields(("c", "1")), 600)],
                      [edge("m", "a"), edge("a", "b"), edge("b", "c")])
    pin = {"b": {"main": [{"json": {"made": "up"}}]}}
    first = start(client, people["mia"], ids["Invoices"], flow, stop_at="c", pinned=pin)
    assert run_now(client, first)[1]["c"][1]["main"][0]["json"]["made"] == "up"
    second = start(client, people["mia"], ids["Invoices"], flow, stop_at="c", reuse_run=first)
    _status, steps = run_now(client, second)
    assert steps["c"][1]["main"][0]["json"] == {"a": "ran", "b": "ran", "c": "1"} and not steps["b"][0]
    third = start(client, people["mia"], ids["Invoices"], flow, stop_at="c", reuse_run=second)
    assert run_now(client, third)[1]["b"][0]  # what really ran is taken, as before


class _Shaky(NodeType):
    type, label, description, group = "shaky", "Shaky", "Fails the first time.", "action"
    tries = 0

    @staticmethod
    def run_item(ctx, index, item):
        _Shaky.tries += 1
        if _Shaky.tries == 1:
            raise StepFailed("The service did not answer.")
        return [item]


def test_a_package_that_succeeds_when_tried_again_has_no_failed_step(monkeypatch):
    from flowyard import nodes

    monkeypatch.setitem(nodes.REGISTRY, "shaky", _Shaky)
    monkeypatch.setattr(_Shaky, "tries", 0)
    flow = packaged()
    next(one for one in flow["nodes"] if one["id"] == "d")["type"] = "shaky"
    next(one for one in flow["nodes"] if one["id"] == "c")["settings"] = {"retry": {"max": 1, "wait_seconds": 1}}
    outcome, records = _run(flow, [{"n": 1}])
    assert outcome.status == "success" and (records["d"].status, records["d"].times) == ("success", 2)


def test_a_step_pinned_in_a_package_gives_its_data_in_each_call():
    """The first Run package had them, and what followed the second one was skipped (review of the audit's changes)."""
    flow = packaged()
    second = {**next(one for one in flow["nodes"] if one["id"] == "c"), "id": "c2", "name": "Again", "position": [200, 300]}
    flow["nodes"] += [second, node("after2", "noOp", "After the second", None, 600, 300)]
    flow["edges"] += [edge("m", "c2"), edge("c2", "after2")]
    pinned = {"d": {"input": [], "outputs": {"main": [{"json": {"pinned": 1}}]}, "times": 0}}
    _outcome, records = _run(flow, [{"n": 1}], reuse=pinned)
    assert _given(records["c"]) == _given(records["c2"]) == _given(records["after2"]) == [{"pinned": 1}]


def test_a_run_with_a_package_gives_what_its_last_step_gave():
    """A webhook that answers after the last step answered {}: the packages' records come last (A4-14)."""
    assert [one["json"]["done"] for one in _run(packaged(), [{"n": 1}])[0].last_items] == ["1"]
    ending = packaged()  # with Run package as the last step: what reached the package's output
    ending["nodes"] = [one for one in ending["nodes"] if one["id"] != "after"]
    ending["edges"] = [one for one in ending["edges"] if one["to"] != "after"]
    assert [one["json"]["twice"] for one in _run(ending, [{"n": 2}])[0].last_items] == [4]


# --- a step's data by its name ----------------------------------------------------------------------------------------------

def test_a_turned_off_step_is_read_by_its_name_once_everywhere(world):
    """An IF turned off gives its items to both outputs; in a run that took the last one's data, and in the preview,
    steps["If"] had them twice."""
    from flowyard.runs import preview

    client, people, ids = world
    off = node("i", "if", "If", {"conditions": []}, 200)
    off["settings"] = {"disabled": True}
    counted = node("s", "set", "Count", fields(("n", "{{ steps['If'] | length }}")), 400)
    flow = definition([node("m", "manualTrigger", "Start"), off, counted], [edge("m", "i"), edge("i", "s", "true")])
    first = start(client, people["mia"], ids["Invoices"], flow)
    assert run_now(client, first)[1]["s"][1]["main"][0]["json"]["n"] == 1
    again = start(client, people["mia"], ids["Invoices"], flow, stop_at="s", reuse_run=first)
    _status, steps = run_now(client, again)
    assert steps["i"][0] and steps["s"][1]["main"][0]["json"]["n"] == 1
    with client.app.state.database.session() as db:
        shown = preview.preview(db, people["mia"], ids["Invoices"], value="{{ steps['If'] | length }}", run_id=first, node_id="s")
        assert shown["result"] == "1"
    ending = definition([node("m", "manualTrigger", "Start"), off], [edge("m", "i")])
    assert len(_run(ending)[0].last_items) == 3  # and as the run's last items once


def test_a_pause_keeps_each_step_s_data_once_and_a_run_that_waits_from_before_goes_on(monkeypatch):
    from flowyard import nodes
    from tests.test_engine_pause import _Asks

    monkeypatch.setitem(nodes.REGISTRY, "testAsks", _Asks)
    steps = [node(f"s{number}", "set", f"Step {number}", fields((f"f{number}", "1")), 200 * number) for number in range(1, 9)]
    ask, after = node("a", "testAsks", "Ask", None, 2000), node("z", "set", "After", fields(("got", "{{ steps['Step 1'][0].f1 }}")), 2200)
    ids = ["m", *(one["id"] for one in steps), "a"]
    flow = definition([node("m", "manualTrigger", "Start"), *steps, ask, after],
                      [*(edge(one, two) for one, two in zip(ids, ids[1:], strict=False)), edge("a", "z", "yes")])
    paused = _run(flow, [{"text": "x" * 100_000}])[0].paused
    size = len(json.dumps(paused))
    assert size < 1_250_000 and "by_name" not in paused  # nine steps and the last: it was twice that
    before = {**paused, "by_name": {"Step 1": [{"f1": "kept then"}]}}
    before.pop("skipped")
    for snapshot, got in ((json.loads(json.dumps(paused)), "1"), (before, "kept then")):
        outcome, records = _run(flow, resume={"paused": snapshot, "wake": {"reason": "answered"}})
        assert outcome.status == "success" and _given(records["z"])[0]["got"] == got


# --- the way to a step --------------------------------------------------------------------------------------------------------

def test_a_run_to_a_step_does_not_go_along_a_connection_turned_off():
    """A call was made, a mail sent, on the way to a step that got nothing of it."""
    flow = definition([node("m", "manualTrigger", "Start"), node("mail", "noOp", "Send it", None, 200),
                       node("read", "noOp", "Read", None, 200, 200), node("s", "noOp", "Look at it", None, 400)],
                      [edge("m", "mail"), edge("m", "read"), edge("read", "s"), edge("mail", "s", disabled=True)])
    outcome, records = _run(flow, stop_at="s")
    assert outcome.status == "success" and set(records) == {"m", "read", "s"}
    only = definition(flow["nodes"], [edge("m", "mail"), edge("mail", "s", disabled=True)])
    outcome, records = _run(only, stop_at="s")
    assert (outcome.status, outcome.error_message, records) == ("error", walk.NOT_REACHED, {})
    whole, records = _run(only)  # a whole run walks it, and it gets nothing, as before
    assert whole.status == "success" and records["s"].status == "skipped"


# --- values no run keeps ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("on_error", ["stop", "continue"])
def test_a_whole_number_too_long_is_the_step_s_error(on_error):
    """It broke the whole run, past Retry and On error, and the step was in no record."""
    flow = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("big", "{{ 10 ** 6000 }}")), 200),
                       node("z", "noOp", "After", None, 400)], [edge("m", "s"), edge("s", "z")])
    flow["nodes"][1]["settings"] = {"on_error": on_error}
    outcome, records = _run(flow, [{"n": 1}])
    assert records["s"].error["message"] == item_tools.TOO_LONG
    assert outcome.status == ("error" if on_error == "stop" else "success") and ("z" in records) == (on_error == "continue")
    assert item_tools.to_data(10**4199) == 10**4199
