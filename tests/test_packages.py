# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packages of steps (plan 38; spec 2026-12-04-flowyard-step-packages-design.md): a package drawn once as a frame,
called by Run package; its checks (Task 1) and its run (Task 2)."""
from __future__ import annotations

import pytest

from flowyard import definitions
from flowyard.engine import packages, walk
from tests._engine import context, definition, edge, fields, node
from tests.test_run_to_a_step import world  # noqa: F401 - the run service's world (a run to a step with pins)


def in_package(made, package_id):
    return {**made, "package": package_id}


def flow(extra_nodes=(), extra_edges=(), packs=None):
    """Start → Call (package p) → After; p: In → Double → Out."""
    made = definition([node("m", "manualTrigger", "Start"),
                       node("c", "runPackage", "Call", {"package": "p"}, 200),
                       node("after", "set", "After", fields(("done", "1")), 400),
                       in_package(node("pi", "packageInput", "In", None, 0, 300), "p"),
                       in_package(node("d", "set", "Double", fields(("twice", "{{ json.n * 2 }}")), 200, 300), "p"),
                       in_package(node("po", "packageOutput", "Out", None, 400, 300), "p"), *extra_nodes],
                      [edge("m", "c"), edge("c", "after"), edge("pi", "d"), edge("d", "po"), *extra_edges])
    made["packages"] = packs if packs is not None else [{"id": "p", "name": "Double it", "folded": False}]
    return made


def problems(made, full=True):
    return [problem.message for problem in definitions.check(made, full=full)[0]]


def test_a_good_package_passes():
    assert problems(flow()) == []
    assert packages.members(flow(), "p") == {"pi", "d", "po"} and packages.ends(flow(), "p") == ("pi", "po")


@pytest.mark.parametrize("packs", [[{"id": "p"}], [{"id": "p", "name": ""}], [{"id": "p", "name": "x" * 61}],
                                   [{"id": "p", "name": "A"}, {"id": "q", "name": "a"}], "nope"])
def test_a_package_s_shape_is_checked(packs):
    assert problems(flow(packs=packs))


def test_a_package_has_one_input_and_one_output():
    assert packages.ONE_INPUT_ONE_OUTPUT in problems(flow([in_package(node("pi2", "packageInput", "In 2", None, 0, 400),
                                                                      "p")]))
    made = flow()
    made["nodes"] = [one for one in made["nodes"] if one["id"] != "po"]
    made["edges"] = [one for one in made["edges"] if one["to"] != "po"]
    assert packages.ONE_INPUT_ONE_OUTPUT in problems(made)


def test_a_connection_never_crosses_a_frame():
    assert packages.ACROSS_A_FRAME in problems(flow(extra_edges=[edge("d", "after")]))


@pytest.mark.parametrize("kind", ["manualTrigger", "loop", "approval"])
def test_no_trigger_loop_or_approval_inside(kind):
    assert packages.NOT_INSIDE in problems(flow([in_package(node("x", kind, "Inside", {}, 300, 400), "p")]))


def test_run_package_names_a_package_of_the_workflow():
    made = flow()
    made["nodes"][1]["params"]["package"] = "missing"
    assert packages.NO_SUCH_PACKAGE in problems(made)


def test_a_step_names_a_package_that_exists():
    assert problems(flow([in_package(node("x", "noOp", "Lost", None, 0, 500), "ghost")]))


def test_a_circle_of_packages_is_refused():
    made = flow([in_package(node("q_in", "packageInput", "Q in", None, 0, 600), "q"),
                 in_package(node("q_call", "runPackage", "Q calls P", {"package": "p"}, 200, 600), "q"),
                 in_package(node("q_out", "packageOutput", "Q out", None, 400, 600), "q"),
                 in_package(node("p_call", "runPackage", "P calls Q", {"package": "q"}, 300, 300), "p")],
                [edge("q_in", "q_call"), edge("q_call", "q_out")],
                [{"id": "p", "name": "P", "folded": False}, {"id": "q", "name": "Q", "folded": True}])
    assert packages.CIRCLE in problems(made)


def test_the_ends_live_only_in_a_package():
    assert packages.ENDS_IN_A_PACKAGE in problems(flow([node("loose", "packageOutput", "Loose", None, 600, 0)]))


# --- the run (Task 2) ------------------------------------------------------------------------------------------

def _run(made, items=({"json": {"n": 1}}, {"json": {"n": 2}}), **overrides):
    records = []
    outcome = walk.run(made, start_node_id="m", first_items=[dict(one) for one in items],
                       context=context(**overrides), on_step=records.append)
    return outcome, records


def _twice():
    """Start → Call → Call again → After, both calling p."""
    made = flow()
    made["nodes"].insert(2, node("c2", "runPackage", "Call again", {"package": "p"}, 300))
    made["edges"] = [one for one in made["edges"] if not (one["from"] == "c" and one["to"] == "after")]
    made["edges"] += [edge("c", "c2"), edge("c2", "after")]
    return made


def test_a_package_called_twice_runs_as_its_steps_would():
    outcome, records = _run(_twice())
    assert outcome.status == "success"
    after = next(record for record in records if record.node_id == "after")
    assert [item["json"] for item in after.outputs["main"]] == [{"n": 1, "twice": 2, "done": "1"},
                                                                 {"n": 2, "twice": 4, "done": "1"}]


def test_a_package_s_records_are_joined():
    _outcome, records = _run(_twice())
    ids = [record.node_id for record in records]
    assert ids.count("d") == 1 and ids.count("pi") == 1 and ids.count("po") == 1
    double = next(record for record in records if record.node_id == "d")
    assert double.times == 2 and double.input_count == 4
    assert len({record.position for record in records}) == len(records)


def test_a_failure_inside_fails_run_package_in_words():
    made = flow()
    made["nodes"][4] = in_package(node("d", "stopAndError", "Double", {"message": "No double today"}, 200, 300), "p")
    outcome, records = _run(made)
    assert outcome.status == "error" and outcome.error_node_id == "c"
    assert next(record for record in records if record.node_id == "d").status == "error"


def test_cancel_stops_a_run_inside_a_package():
    looks = iter([False, False, False] + [True] * 100)  # Start and Call pass; inside the package it stops
    outcome, records = _run(flow(), cancelled=lambda: next(looks))
    assert outcome.status == "canceled" and "after" not in [record.node_id for record in records]


def test_a_package_never_called_never_runs():
    made = flow()
    made["nodes"] = [one for one in made["nodes"] if one["id"] != "c"]
    made["edges"] = [edge("m", "after"), edge("pi", "d"), edge("d", "po")]
    _outcome, records = _run(made)
    assert {record.node_id for record in records} == {"m", "after"}


def test_a_package_s_steps_see_its_input_and_its_own_steps():
    made = flow()
    made["nodes"].append(in_package(node("e", "set", "Echo", fields(("from_double", "{{ steps['Double'][0].twice }}"),
                                                                    ("start_seen", "{{ steps['Start'] is defined }}")),
                                         300, 300), "p"))
    made["edges"] = [one for one in made["edges"] if not (one["from"] == "d" and one["to"] == "po")]
    made["edges"] += [edge("d", "e"), edge("e", "po")]
    _outcome, records = _run(made, items=({"json": {"n": 5}},))
    after = next(record for record in records if record.node_id == "after")
    assert after.outputs["main"][0]["json"]["from_double"] == 10


# --- the review of plan 38 -------------------------------------------------------------------------------------

def test_a_step_not_wired_in_a_package_leaves_the_rest_running():
    """C1: one unconnected step made the whole package walk nothing, silently."""
    made = flow([in_package(node("stray", "noOp", "Stray", None, 300, 500), "p")])
    outcome, records = _run(made)
    after = next(record for record in records if record.node_id == "after")
    assert outcome.status == "success" and len(after.outputs["main"]) == 2
    assert {"pi", "d", "po"} <= {record.node_id for record in records}
    assert packages.NOT_REACHED_IN_PACKAGE in problems(made, full=True)
    assert packages.NOT_REACHED_IN_PACKAGE not in problems(made, full=False)


def test_run_package_inside_a_package_is_refused():
    """I2: a package inside a package lost the inner one's records."""
    made = flow([in_package(node("inner", "runPackage", "Inner", {"package": "p"}, 300, 500), "p")])
    assert packages.NOT_INSIDE in problems(made)


@pytest.mark.parametrize(("where", "value"), [("package", ["p"]), ("params", {"package": {"x": 1}})])
def test_a_package_named_by_anything_but_a_text_is_refused_not_a_crash(where, value):
    """I4: an unhashable value broke the check (500)."""
    made = flow()
    if where == "package":
        made["nodes"][4]["package"] = value
    else:
        made["nodes"][1]["params"] = value
    assert problems(made)


def test_a_package_s_records_come_before_a_pause_s_snapshot():
    """I3: records flushed after the snapshot took the position, so a resumed run reused their numbers."""
    from typing import Any, ClassVar

    from flowyard import nodes
    from flowyard.engine import WaitForAnswer
    from flowyard.nodes.base import NodeType

    class _Asks(NodeType):
        type = "testAsksAfter"
        label = "Asks"
        group = "logic"
        params: ClassVar[list[dict[str, Any]]] = []

        @staticmethod
        def run_batch(ctx):
            if ctx.wake is None:
                raise WaitForAnswer(said={})
            return {"main": list(ctx.items)}

    nodes.REGISTRY["testAsksAfter"] = _Asks
    try:
        made = flow()
        made["nodes"].append(node("ask", "testAsksAfter", "Ask", None, 500))
        made["edges"] = [one for one in made["edges"] if one["from"] != "c"] + [edge("c", "ask"), edge("ask", "after")]
        outcome, records = _run(made)
        assert outcome.status == "waiting" and outcome.paused["position"] == len(records)
    finally:
        del nodes.REGISTRY["testAsksAfter"]


def test_a_timeout_inside_a_package_names_the_step():
    """Review of plan 38, minor: the nested walk's position stayed 0, so its time out named no step."""
    import time

    parent = walk._Walk(flow(), context(deadline=time.monotonic() - 1), lambda _record: None)
    parent.position = 3
    with pytest.raises(walk._Stop) as stopped:
        packages.call(parent, "p", [{"json": {"n": 1}}])
    assert stopped.value.outcome.error_node_id == "pi"


def test_a_package_s_ends_are_never_turned_off():
    made = flow()
    made["nodes"][5]["settings"] = {"disabled": True}
    assert packages.ENDS_ON in problems(made, full=False)


# --- a run to a step of a package (the owner, 11. 12.: a run to the package's input said no start leads there) -------

def test_a_run_to_a_step_of_a_package_goes_through_its_call():
    made = flow()
    made["nodes"].append(in_package(node("late", "set", "Late", fields(("late", "1")), 300, 300), "p"))
    made["edges"] += [edge("d", "late")]
    records = []
    outcome = walk.run(made, start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(),
                       on_step=records.append, stop_at="d")
    ran = [record.node_id for record in records]
    assert outcome.status == "success" and {"m", "c", "pi", "d"} <= set(ran)
    assert not {"after", "late", "po"} & set(ran)  # only the way to the step, inside and outside
    assert next(record for record in records if record.node_id == "d").outputs["main"][0]["json"]["twice"] == 2


def test_a_run_to_the_input_before_a_step_of_a_package():
    records = []
    walk.run(flow(), start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(), on_step=records.append,
             stop_at="d", stop_before=True)
    ran = {record.node_id for record in records}
    assert {"m", "c", "pi"} <= ran and "d" not in ran


def test_the_package_s_input_shows_what_it_was_given():
    _outcome, records = _run(flow())
    given = next(record for record in records if record.node_id == "pi")
    assert given.input_count == 2 and [one["json"] for one in given.input] == [{"n": 1}, {"n": 2}]


def test_the_run_service_takes_a_step_of_a_called_package_and_refuses_one_of_none():
    from flowyard.projects import Invalid
    from flowyard.runs.service import check_stop_at

    check_stop_at(flow(), "m", "d")
    made = flow()
    made["nodes"] = [one for one in made["nodes"] if one["id"] != "c"]
    made["edges"] = [edge("m", "after"), edge("pi", "d"), edge("d", "po")]
    with pytest.raises(Invalid):
        check_stop_at(made, "m", "d")  # nothing calls the package


def test_the_input_before_a_package_s_input_shows_what_it_is_given():  # code review of 1.2.1, I1 (was a KeyError)
    records = []
    outcome = walk.run(flow(), start_node_id="m", first_items=[{"json": {"n": 1}}], context=context(),
                       on_step=records.append, stop_at="pi", stop_before=True)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert "d" not in {record.node_id for record in records}
    assert next(record for record in records if record.node_id == "pi").input_count == 1


def test_a_run_package_turned_off_is_no_way_into_its_package():  # code review of 1.2.1, I3
    from flowyard.projects import Invalid
    from flowyard.runs.service import check_stop_at

    made = flow()
    made["nodes"][1] = {**made["nodes"][1], "settings": {"disabled": True}}
    assert packages.through(made, "m", "d")[2] is None
    with pytest.raises(Invalid):
        check_stop_at(made, "m", "d")


def _to_d(made, n=1):
    records = []
    outcome = walk.run(made, start_node_id="m", first_items=[{"json": {"n": n}}], context=context(),
                       on_step=records.append, stop_at="d")
    return outcome, {record.node_id: record for record in records}


def test_a_run_to_a_package_s_step_cuts_every_call_so_none_goes_past_it():  # code review of 1.2.1 (nit 4, I3)
    made = flow()  # Start → c (p) → after → a2 (p)
    made["nodes"].append(node("a2", "runPackage", "Call again", {"package": "p"}, 600))
    made["edges"] += [edge("after", "a2")]
    assert packages.through(made, "m", "d")[0] == frozenset({"c", "a2"})
    outcome, ran = _to_d(made)
    assert outcome.status == "success" and ran["d"].outputs["main"][0]["json"]["twice"] == 2
    # c's call stops at the step: nothing comes out of it, so what is after it gives nothing either
    assert "po" not in ran and ran["c"].outputs["main"] == [] and ran["after"].status == "skipped"
    # a call on the way to another is cut too: Start → c, and Start → Wait → z (p) → c
    calls = flow([node("y", "noOp", "Wait", None, 100, 100),
                  node("z", "runPackage", "Before", {"package": "p"}, 150, 100)],
                 [edge("m", "y"), edge("y", "z"), edge("z", "c")])
    assert packages.through(calls, "m", "d")[0] == frozenset({"c", "z"})
    outcome, ran = _to_d(calls)
    assert outcome.status == "success" and ran["z"].outputs["main"] == [] and "po" not in ran


def _behind_an_if():
    """Start → IF n > 2: true → c (p); false → Wait → c2 (p)."""
    big = node("i", "if", "Big?", {"conditions": [{"left": "{{ json.n }}", "operator": "greater", "right": "2"}]}, 100)
    made = flow([big, node("y", "noOp", "Wait", None, 200, 100),
                 node("c2", "runPackage", "Call two", {"package": "p"}, 300, 100)],
                [edge("m", "i"), edge("i", "c", "true"), edge("i", "y", "false"), edge("y", "c2")])
    made["edges"] = [one for one in made["edges"] if (one["from"], one["to"]) != ("m", "c")]
    return made


def test_a_run_to_a_package_s_step_goes_through_whichever_call_its_items_take():  # code review of 1.2.1, I3
    for n, call in ((1, "c2"), (5, "c")):
        outcome, ran = _to_d(_behind_an_if(), n)
        assert outcome.status == "success" and ran["d"].outputs["main"][0]["json"]["twice"] == 2 * n, (n, ran)
        assert ran[call].status == "success"


def test_a_call_behind_a_connection_turned_off_is_no_way_in():  # code review of 1.2.1, I3
    made = flow([node("y", "noOp", "Wait", None, 100, 100),
                 node("c2", "runPackage", "Call two", {"package": "p"}, 200, 100)], [edge("m", "y"), edge("y", "c2")])
    made["edges"] = [{**one, "disabled": True} if (one["from"], one["to"]) == ("m", "c") else one
                     for one in made["edges"]]
    assert packages.through(made, "m", "d")[0] == frozenset({"c2"})
    outcome, ran = _to_d(made)
    assert outcome.status == "success" and ran["d"].outputs["main"][0]["json"]["twice"] == 2


def test_the_way_into_a_package_is_found_on_the_steps_as_the_walk_has_them(monkeypatch):  # code review of 1.2.1, nit 5
    from flowyard import step_versions
    from flowyard.runs.service import check_stop_at

    made = flow()
    made["nodes"] = [{**one, "params": {}} if one["id"] == "c" else one for one in made["nodes"]]
    real = step_versions.upgrade

    def upgraded(definition):  # a newer version of Run package names its package where the old one did not
        found = real(definition)
        return {**found, "nodes": [{**one, "params": {"package": "p"}} if one["id"] == "c" else one
                                   for one in found["nodes"]]}

    monkeypatch.setattr(step_versions, "upgrade", upgraded)
    outcome, ran = _to_d(made)
    assert outcome.status == "success" and "d" in ran
    check_stop_at(made, "m", "d")


def test_a_run_to_a_package_s_step_with_a_pin_after_its_call_still_calls_it(world):  # noqa: F811 - review of 1.2.1, I2
    from tests.test_run_to_a_step import run_now, start

    client, people, ids = world
    made = flow()  # Start gives an empty item here: Double sets a value of its own
    made["nodes"] = [{**one, "params": fields(("twice", "2"))} if one["id"] == "d" else one for one in made["nodes"]]
    run_id = start(client, people["mia"], ids["Invoices"], made, stop_at="d",
                   pinned={"after": {"main": [{"json": {"pinned": True}}]}})
    status, steps = run_now(client, run_id)
    assert status == "success" and steps["d"][1]["main"], steps


def test_a_package_s_input_that_refuses_what_it_is_given_shows_it():  # code review of 1.2.1, nit 5
    from flowyard.engine.items import MAX_DEPTH

    deep: dict = {}
    for _ in range(MAX_DEPTH + 2):
        deep = {"in": deep}
    records = []
    parent = walk._Walk(flow(), context(), records.append, {}, None)
    with pytest.raises(Exception):
        packages.call(parent, "p", [{"json": deep}], "c")
    packages.flush(parent)
    failed = next(record for record in records if record.node_id == "pi")
    assert failed.status == "error" and failed.input_count == 1


def test_a_package_s_step_reads_the_steps_that_ran_before_its_call():  # the owner, 11. 12.: a webhook's value
    made = flow()
    path = fields(("path", "/files/{{ steps['Start'][0].who }}/x"))
    made["nodes"] = [{**one, "params": path} if one["id"] == "d" else one for one in made["nodes"]]
    _outcome, records = _run(made, items=({"json": {"who": "ada"}},))
    assert next(record for record in records if record.node_id == "d").outputs["main"][0]["json"]["path"] == "/files/ada/x"
    nested = flow([in_package(node("callq", "runPackage", "Deeper", {"package": "q"}, 300, 300), "p"),
                   in_package(node("qi", "packageInput", "In q", None, 0, 500), "q"),
                   in_package(node("qd", "set", "Use q", path, 200, 500), "q"),
                   in_package(node("qo", "packageOutput", "Out q", None, 400, 500), "q")],
                  [edge("d", "callq"), edge("qi", "qd"), edge("qd", "qo")],
                  packs=[{"id": "p", "name": "P", "folded": False}, {"id": "q", "name": "Q", "folded": False}])
    nested["edges"] = [one for one in nested["edges"] if (one["from"], one["to"]) != ("d", "po")] + [edge("callq", "po")]
    _outcome, records = _run(nested, items=({"json": {"who": "ada", "n": 1}},))
    # a package's package's steps have their records too (found with this: they were lost)
    assert {"qi", "qd", "qo"} <= {record.node_id for record in records}
    assert next(record for record in records if record.node_id == "qd").outputs["main"][0]["json"]["path"] == "/files/ada/x"


def test_a_run_to_a_package_s_step_calls_it_also_when_the_call_is_pinned(world):  # noqa: F811 - review of 1.2.1, I4
    from tests.test_run_to_a_step import run_now, start

    client, people, ids = world
    made = flow()
    made["nodes"] = [{**one, "params": fields(("twice", "2"))} if one["id"] == "d" else one for one in made["nodes"]]
    run_id = start(client, people["mia"], ids["Invoices"], made, stop_at="d",
                   pinned={"c": {"main": [{"json": {"pinned": True}}]}})
    status, steps = run_now(client, run_id)
    assert status == "success" and steps["d"][1]["main"], steps


def test_a_run_to_a_package_s_step_runs_no_step_that_reaches_it_only_by_a_connection_turned_off():  # review, 1.2.1
    made = flow([in_package(node("b", "set", "Aside", fields(("aside", "1")), 100, 400), "p")],
                [edge("pi", "b"), {**edge("b", "d"), "disabled": True}])
    outcome, ran = _to_d(made)
    assert outcome.status == "success" and "d" in ran and "b" not in ran
