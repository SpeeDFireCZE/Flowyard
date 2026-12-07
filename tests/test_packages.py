# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packages of steps (plan 38; spec 2026-12-04-flowyard-step-packages-design.md): a package drawn once as a frame,
called by Run package; its checks (Task 1) and its run (Task 2)."""
from __future__ import annotations

import pytest

from flowyard import definitions
from flowyard.engine import packages, walk
from tests._engine import context, definition, edge, fields, node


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
