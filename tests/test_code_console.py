# SPDX-License-Identifier: AGPL-3.0-or-later
"""console.log in Code (plan 39; spec 2026-12-05 vars and console, B): lines in the step's record, kept before a
throw, joined across a loop's batches, at most 200 a step and 1000 characters a line."""
from __future__ import annotations

from flowyard.engine import walk
from tests._engine import context, definition, edge, node
from tests.test_code_step import _run


def test_console_lines_reach_the_record():
    outcome, record = _run('console.log("count", items.length, {a: 1}); console.warn("careful"); return items;')
    assert outcome.status == "success"
    assert record.log == ['count 2 {"a":1}', "careful"]


def test_a_step_without_lines_has_none():
    _outcome, record = _run("return items;")
    assert record.log is None


def test_for_each_item_gathers_every_item_s_lines():
    _outcome, record = _run('console.log("item", index); return item;', mode="each")
    assert record.log == ["item 0", "item 1"]


def test_lines_before_a_throw_are_kept():
    outcome, record = _run('console.log("about to fail"); throw new Error("no");')
    assert outcome.status == "error" and record.log == ["about to fail"]


def test_at_most_200_lines_of_1000_characters():
    """The lines cut as the worker keeps them, after their secrets are masked (one cut in its middle was masked no more)."""
    from flowyard.runs.records import kept_log

    _outcome, record = _run('for (let i = 0; i < 250; i++) console.log("x".repeat(990) + "s3cret-token"); return items;')
    kept = kept_log(record.log, ["s3cret-token"])
    assert len(kept) == 201 and all(len(line) <= 1000 for line in kept[:200]) and "s3cret" not in "".join(kept[:200])
    assert record.log[-1] == {"message": "… {count} more lines were left out", "values": {"count": 50}}


def test_a_loop_joins_its_lines():
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 1}, 200),
                       node("c", "code", "Code", {"mode": "all", "code": 'console.log("batch", items[0].n); return items;'},
                            400)],
                      [edge("m", "l"), edge("l", "c", "batch"), {"from": "c", "output": "main", "to": "l", "input": "back"}])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {"n": 1}}, {"json": {"n": 2}}],
                       context=context(), on_step=records.append)
    assert outcome.status == "success"
    assert next(one for one in records if one.node_id == "c").log == ["batch 1", "batch 2"]


def test_the_run_page_and_the_api_show_the_console(client):
    from flowyard.models import Workflow, utcnow
    from flowyard.runs import records
    from tests._world import API, build, sign_in

    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=definition([], []),
                             version_number=None, triggered_by=people["mia"].id)
        for position, (node_id, log) in enumerate((("m", None), ("c", ["count 2", "<b>careful</b>"]))):
            records.add_step(db, run.id, {"position": position, "node_id": node_id, "node_name": node_id.upper(),
                                          "node_type": "code", "status": "success", "started_at": utcnow(),
                                          "finished_at": utcnow(), "duration_ms": 1, "input": [{"json": {}}],
                                          "input_count": 1, "input_shown": 1, "outputs": {"main": []},
                                          "output_counts": {"main": 0}, "outputs_shown": {"main": 0}, "error": None,
                                          "log": log})
        run_id = run.id
    sign_in(client, people["mia"])
    page = client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}?step=c").text
    assert "data-step-console" in page and "count 2\n&lt;b&gt;careful&lt;/b&gt;" in page
    assert page.count("data-step-console") == 1
    steps = client.get(f"/api/v1/runs/{run_id}", headers=API).json()["steps"]
    assert all("log" not in one for one in steps)  # the list stays light (review of the night)
    one = client.get(f"/api/v1/runs/{run_id}/steps/c", headers=API).json()
    assert one["log"] == ["count 2", "<b>careful</b>"]
