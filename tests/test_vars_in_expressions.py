# SPDX-License-Identifier: AGPL-3.0-or-later
"""`vars` in expressions and in Code (plan 39; spec 2026-12-05 vars and console, A): the project's variables as the
run's environment has them, read once per run, a write seen after it."""
from __future__ import annotations

import itertools

import pytest

from flowyard import variables
from flowyard.engine import walk
from tests import test_expression_preview as preview_tests
from tests import test_variable_steps as variable_tests
from tests._engine import context, definition, edge, fields, node
from tests._world import sign_in

_variables = variable_tests._variables
preview = preview_tests.preview


@pytest.fixture
def world(database):
    """The project finance with limit (100, UAT 5) and region (eu), as test_variable_steps has it."""
    from tests._world import build

    people, ids = build(database)
    with database.session() as db:
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="limit", type="number", production="100",
                         uat="5", uat_same=False, comment="")
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="region", type="text", production="eu",
                         uat=None, uat_same=True, comment="")
    return database, people, ids


@pytest.fixture
def preview_world(client):
    """A run of Invoices in UAT whose step Set got items, as test_expression_preview has it."""
    from flowyard.models import Workflow, utcnow
    from flowyard.runs import records
    from tests._world import build

    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=preview_tests.FLOW,
                             version_number=None, triggered_by=people["mia"].id)
        for position, (node_id, kind) in enumerate((("m", "manualTrigger"), ("s", "set"))):
            records.add_step(db, run.id, {"position": position, "node_id": node_id, "node_name": node_id,
                                          "node_type": kind, "status": "success", "started_at": utcnow(),
                                          "finished_at": utcnow(), "duration_ms": 1, "input": [{"json": {}}],
                                          "input_count": 1, "input_shown": 1, "outputs": {"main": [{"json": {}}]},
                                          "output_counts": {"main": 1}, "outputs_shown": {"main": 1}, "error": None})
        run_id = run.id
    return client, people, ids, run_id


def _run(database, ids, people, steps, environment="uat", with_project=True):
    flow = definition([node("m", "manualTrigger", "Start"), *steps],
                      [edge("m", steps[0]["id"])] + [edge(one["id"], two["id"]) for one, two in itertools.pairwise(steps)])
    records = []
    hook = _variables(database, ids["Invoices"], environment, people["mia"].id) if with_project else None
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"amount": 7}}],
                       context=context(environment=environment, variables=hook), on_step=records.append)
    assert outcome.status == "success", outcome
    return records[-1].outputs["main"][0]["json"]


def _set(node_id, *pairs, x=200):
    return node(node_id, "set", node_id.upper(), fields(*pairs), x)


def test_an_expression_reads_a_variable(world):
    database, people, ids = world
    shown = _run(database, ids, people, [_set("s", ("limit", "{{ vars.limit }}"), ("region", "{{ vars['region'] }}"))])
    assert shown["limit"] == 5 and shown["region"] == "eu"


def test_vars_follow_the_environment(world):
    database, people, ids = world
    assert _run(database, ids, people, [_set("s", ("limit", "{{ vars.limit }}"))], "production")["limit"] == 100


def test_a_written_variable_is_seen_after_the_write(world):
    database, people, ids = world
    shown = _run(database, ids, people, [
        _set("a", ("before", "{{ vars.limit }}")),
        node("w", "writeVariable", "Write as", {"name": "limit", "value": "9", "type": "number"}, 400),
        _set("b", ("after", "{{ vars.limit }}"), ("made", "{{ vars.fresh is defined }}"), x=600),
        node("w2", "writeVariable", "Write fresh", {"name": "fresh", "value": "yes", "type": "text"}, 800),
        _set("c", ("fresh", "{{ vars.fresh }}"), x=1000)])
    assert shown["before"] == 5 and shown["after"] == 9 and shown["made"] is False and shown["fresh"] == "yes"


def test_vars_without_a_project_is_empty(world):
    database, people, ids = world
    shown = _run(database, ids, people, [_set("s", ("count", "{{ vars | length }}"),
                                              ("known", "{{ vars.limit is defined }}"))], with_project=False)
    assert shown["count"] == 0 and shown["known"] is False


def test_vars_are_read_once_per_run(world):
    database, people, ids = world
    asked = []
    hook = _variables(database, ids["Invoices"], "uat", people["mia"].id)
    counted = lambda action, given: asked.append(action) or hook(action, given)
    flow = definition([node("m", "manualTrigger", "Start"), _set("a", ("x", "{{ vars.limit }}")),
                       _set("b", ("y", "{{ vars.region }}"), x=400)], [edge("m", "a"), edge("a", "b")])
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}, {"json": {}}],
             context=context(environment="uat", variables=counted), on_step=lambda _record: None)
    assert asked == ["read"]


def test_code_reads_vars(world):
    database, people, ids = world
    shown = _run(database, ids, people, [node("c", "code", "Code", {
        "mode": "all", "code": "return items.map((one) => ({ ...one, limit: vars.limit, region: vars.region }));"},
        200)])
    assert shown == {"amount": 7, "limit": 5, "region": "eu"}


def test_the_preview_shows_vars(preview_world):
    client, people, ids, run_id = preview_world
    with client.app.state.database.session() as db:
        variables.create(db, db.merge(people["mia"]), ids["finance"], name="base", type="text",
                         production="https://prod.example", uat="https://uat.example", uat_same=False, comment="")
    sign_in(client, people["mia"])
    assert preview(client, ids["Invoices"], "{{ vars.base }}/orders", run_id).json()["result"] == \
        "https://uat.example/orders"
