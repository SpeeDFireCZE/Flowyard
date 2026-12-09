# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 4 (the owner, 3. 12.): pinned data, the editor's only: a run of the editor's content may carry a
step's output pinned in the page; that step gives it instead of running, and the steps that lead only to pinned
ones do not run either. Such a run is a debug run; a saved version's run, or production's, takes no pins."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard.models import Execution
from flowyard.projects import Invalid
from tests._engine import definition, edge, fields, node
from tests._world import API, sign_in
from tests.test_run_to_a_step import run_now, start, world  # noqa: F401

FLOW = definition([node("m", "manualTrigger", "Start"),
                   node("h", "httpRequest", "Call", {"url": "http://192.0.2.1/never"}, 200),
                   node("s", "set", "Use", fields(("seen", "{{ json.x }}")), 400),
                   node("c", "set", "Side", fields(("z", "3")), 200, 200)],
                  [edge("m", "h"), edge("h", "s"), edge("m", "c")])
PINNED = {"h": {"main": [{"json": {"x": 7}}]}}


def test_a_pinned_step_gives_its_data_and_what_leads_only_to_it_does_not_run(world):  # noqa: F811
    client, people, ids = world
    run_id = start(client, people["mia"], ids["Invoices"], FLOW, pinned=PINNED)
    status, steps = run_now(client, run_id)
    assert status == "success"
    assert steps["h"] == (True, {"main": [{"json": {"x": 7}}]})  # pinned: taken, not run
    assert steps["s"][1]["main"][0]["json"]["seen"] in (7, "7") and not steps["s"][0]
    assert not steps["c"][0]  # the start still runs: it leads to a step that is no pin's (Side)
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).debug  # listed nowhere (plan 26)


def test_a_start_that_leads_only_to_pins_does_not_run():
    from flowyard.runs import service

    flow = definition([node("m", "manualTrigger", "Start"), node("h", "httpRequest", "Call", {}, 200),
                       node("s", "set", "Use", fields(("x", "1")), 400)], [edge("m", "h"), edge("h", "s")])
    assert service.leading_only_to(flow, {"h"}) == {"m"}


@pytest.mark.parametrize(("pins", "values"), [
    ({"gone": {"main": []}}, {}),                         # no such step
    ({"h": {"main": "not items"}}, {}),                   # no list of items
    (PINNED, {"environment": "production"}),             # never production's
])  # an output the step has no more is left out, not refused (review of plans 74-75, I2; test_switch_cases)
def test_pins_that_do_not_hold_are_refused(world, pins, values):  # noqa: F811
    client, people, ids = world
    with pytest.raises(Invalid):
        start(client, people["mia"], ids["Invoices"], FLOW, pinned=pins, **values)


def test_the_api_takes_pins_with_the_editor_s_content(world):  # noqa: F811
    client, people, ids = world
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=API,
                         json={"definition": FLOW, "pinned": PINNED})
    assert answer.status_code == 202
    with client.app.state.database.session() as db:
        run = db.scalar(select(Execution).order_by(Execution.id.desc()))
        assert run.debug and run.reused["h"]["outputs"] == PINNED["h"]


def test_run_to_a_step_before_a_pinned_one_runs_that_step(world):  # noqa: F811
    """Review I2: Start → A → Call (pinned) → Use: Run to A runs Start and A; a pin after them skips nothing."""
    client, people, ids = world
    chain = definition([node("m", "manualTrigger", "Start"), node("a", "set", "A", fields(("x", "1")), 200),
                        node("h", "httpRequest", "Call", {"url": "http://192.0.2.1/never"}, 400),
                        node("s", "set", "Use", fields(("y", "2")), 600)],
                       [edge("m", "a"), edge("a", "h"), edge("h", "s")])
    for before in (False, True):
        run_id = start(client, people["mia"], ids["Invoices"], chain, stop_at="a", stop_before=before, pinned=PINNED)
        status, steps = run_now(client, run_id)
        assert status == "success" and not steps["m"][0], (before, steps)
        if not before:
            assert not steps["a"][0] and steps["a"][1]["main"][0]["json"]["x"] in (1, "1")


def test_a_pinned_step_turned_off_gives_its_pinned_data(world):  # noqa: F811
    """Review of 4. 12., minor 6: a pin is the editor's own choice for that step; it wins over Off."""
    client, people, ids = world
    flow = {**FLOW, "nodes": [{**one, "settings": {"disabled": True}} if one["id"] == "h" else one
                              for one in FLOW["nodes"]]}
    run_id = start(client, people["mia"], ids["Invoices"], flow, pinned=PINNED)
    status, steps = run_now(client, run_id)
    assert status == "success" and steps["h"] == (True, {"main": [{"json": {"x": 7}}]})
