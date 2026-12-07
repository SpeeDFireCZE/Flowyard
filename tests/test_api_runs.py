# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting a run by hand and reading runs through the API (design of runs, B3, B7; plan 12,
Task 6). Who may do what across every role is in test_rights_matrix.py; here: what the answers
hold, the refusals and the files."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from flowyard import workflow_versions
from flowyard.models import AuditEvent, Execution, Workflow, utcnow
from flowyard.runs import records, service
from tests._engine import definition, edge, fields, node
from tests._world import API, build, set_role, sign_in

FLOW = definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set", fields(("x", "1")), 200)],
                  [edge("m", "s")])
TWO_TRIGGERS = definition([node("m", "manualTrigger", "Start"), node("w", "webhookTrigger", "Hook",
                                                                       {"path": "orders", "method": "POST"}, 0, 200),
                           node("s", "set", "Set", fields(("x", "1")), 200)], [edge("m", "s"), edge("w", "s")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def _start(client, workflow_id, **body):
    return client.post(f"/api/v1/workflows/{workflow_id}/runs", json=body, headers=API)


def test_a_runner_starts_the_uat_version_an_editor_the_editor_s_content(world):
    """A runner who may not edit runs the UAT version, never content sent along (plan 21: it could hold
    another's credentials); an editor runs the editor's content."""
    client, people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    sign_in(client, people["otto"])
    answer = _start(client, ids["Invoices"], definition=FLOW)
    assert answer.status_code == 202 and answer.json()["status"] == "queued"
    with client.app.state.database.session() as db:
        run = db.get(Execution, answer.json()["id"])
        assert (run.environment, run.version_number, run.trigger_type, run.start_node_id, run.triggered_by) == \
            ("uat", None, "manualTrigger", "m", people["otto"].id)
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.target_id == str(ids["Invoices"]))
                         .order_by(AuditEvent.id.desc()).limit(1)) == "workflow.run_started"
    set_role(client.app.state.database, ids["finance"], people["otto"], "runner")
    refused = _start(client, ids["Invoices"], definition=FLOW)  # its UAT version is the empty first one
    assert refused.status_code == 422
    assert refused.json()["problems"][0]["message"] == "The workflow needs a trigger: a step that starts it."
    with client.app.state.database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=FLOW)
    answer = _start(client, ids["Invoices"], definition=FLOW)
    assert answer.status_code == 202
    with client.app.state.database.session() as db:
        assert db.get(Execution, answer.json()["id"]).version_number == 2


def test_a_viewer_may_not_start_a_run(world):
    client, people, ids = world
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    answer = _start(client, ids["Invoices"], definition=FLOW)
    assert answer.status_code == 403 and "permission" in answer.json()["message"]


def test_several_triggers_want_the_one_to_start_with(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    refused = _start(client, ids["Invoices"], definition=TWO_TRIGGERS)
    assert refused.status_code == 422
    assert refused.json()["problems"] == [{"field": "start_node_id",
                                           "message": "Choose the trigger to start with: Start, Hook."}]
    # a Webhook start waits for a call of its test address, never runs a made-up one (plan 19)
    waits = _start(client, ids["Invoices"], definition=TWO_TRIGGERS, start_node_id="w")
    assert waits.status_code == 422 and waits.json()["problems"] == [
        {"field": "webhook_call", "message": "A Webhook start waits for a call of its test address."}]
    assert _start(client, ids["Invoices"], definition=TWO_TRIGGERS, start_node_id="s").status_code == 422


def test_the_editor_s_content_is_checked_as_a_save_to_uat_checks_it(world):
    """Review of plan 12, I2 and M5: the editor's content was checked for its shape only, so rows
    without a limit, an id too long for the database or a name with a NUL went into a run."""
    client, people, ids = world
    sign_in(client, people["mia"])
    no_trigger = definition([node("s", "set", "Set", fields(("x", "1")))], [])
    assert _start(client, ids["Invoices"], definition=no_trigger).status_code == 422
    looping = definition([node("m", "manualTrigger", "Start"), node("a", "set", "A", x=200), node("b", "set", "B", x=400)],
                         [edge("m", "a"), edge("a", "b"), edge("b", "a")])
    refused = _start(client, ids["Invoices"], definition=looping)
    assert refused.status_code == 422
    assert "The connections go round in a circle." in [problem["message"] for problem in refused.json()["problems"]]
    for bad in (definition([node("m" * 65, "manualTrigger", "Start")], []),
                definition([node("m", "manualTrigger", "Sta\x00rt")], []),
                definition([node("m", "manualTrigger", "Start"),
                            node("s", "set", "Set", {"fields": [{"name": f"f{n}", "value": "1"} for n in range(201)]})],
                           [edge("m", "s")])):
        answer = _start(client, ids["Invoices"], definition=bad)
        assert answer.status_code == 422, answer.text
        assert all(problem["field"].startswith("definition") for problem in answer.json()["problems"])
    with client.app.state.database.session() as db:
        assert db.scalar(select(Execution.id).limit(1)) is None


def _a_run_with_a_file(client, people, ids, mime="text/html", name='../../x"\r\n.html'):
    database, store = client.app.state.database, client.app.state.files
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=None,
                             triggered_by=people["mia"].id)
        ref = store.put(db, io.BytesIO(b"<script>alert(1)</script>"), execution_id=run.id, name=name, mime=mime,
                        max_bytes=1000, run_left=1000)
        records.add_step(db, run.id, {"position": 0, "node_id": "m", "node_name": "Start", "node_type": "manualTrigger",
                                      "status": "success", "started_at": utcnow(), "finished_at": utcnow(),
                                      "duration_ms": 1, "input": [], "input_count": 0, "input_shown": 0,
                                      "outputs": {"main": [{"json": {"a": 1}, "binary": {"file": ref.to_json()}}]},
                                      "output_counts": {"main": 1}, "outputs_shown": {"main": 1}, "error": None})
        return run.id, ref.id


def test_a_run_its_steps_and_a_step_s_data(world):
    client, people, ids = world
    run_id, _file = _a_run_with_a_file(client, people, ids)
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/runs/{run_id}", headers=API).status_code == 404
    sign_in(client, people["mia"])
    shown = client.get(f"/api/v1/runs/{run_id}", headers=API).json()
    assert (shown["id"], shown["workflow"]["id"], shown["status"], shown["environment"], shown["trigger"]) == \
        (run_id, ids["Invoices"], "queued", "uat", "manualTrigger")
    assert shown["definition"]["nodes"][0]["name"] == "Start"
    assert [(step["node_id"], step["status"], step["output_counts"]) for step in shown["steps"]] == \
        [("m", "success", {"main": 1})]
    assert "outputs" not in shown["steps"][0]
    data = client.get(f"/api/v1/runs/{run_id}/steps/m", headers=API).json()
    assert data["outputs"]["main"][0]["json"] == {"a": 1} and data["outputs_shown"] == {"main": 1}
    assert client.get(f"/api/v1/runs/{run_id}/steps/nothing", headers=API).status_code == 404


def test_a_file_is_always_an_attachment_with_a_safe_name(world):
    """Review Focus 3."""
    client, people, ids = world
    run_id, file_id = _a_run_with_a_file(client, people, ids)
    sign_in(client, people["mia"])
    answer = client.get(f"/api/v1/runs/{run_id}/files/{file_id}", headers=API)
    assert answer.status_code == 200 and answer.content == b"<script>alert(1)</script>"
    disposition = answer.headers["content-disposition"]
    assert disposition.startswith("attachment;") and "\r" not in disposition and "\n" not in disposition
    assert 'filename="x_.html"' in disposition and "filename*=UTF-8''" in disposition
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert answer.headers["content-type"].startswith("text/html")
    for other in ("..%2F..%2Fetc", "nope", "x" * 40):
        assert client.get(f"/api/v1/runs/{run_id}/files/{other}", headers=API).status_code == 404, other


def test_a_workflow_in_the_trash_hides_its_runs(world):
    """Review Focus 4."""
    client, people, ids = world
    run_id, file_id = _a_run_with_a_file(client, people, ids)
    sign_in(client, people["mia"])
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Invoices"]).deleted_at = utcnow()
    for path in (f"/api/v1/runs/{run_id}", f"/api/v1/runs/{run_id}/steps/m", f"/api/v1/runs/{run_id}/files/{file_id}",
                 f"/api/v1/workflows/{ids['Invoices']}/runs"):
        assert client.get(path, headers=API).status_code == 404, path


def test_cancel_stops_a_queued_run(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    run_id = _start(client, ids["Invoices"], definition=FLOW).json()["id"]
    answer = client.post(f"/api/v1/runs/{run_id}/cancel", json={}, headers=API)
    assert answer.status_code == 200 and answer.json()["status"] == "canceled"


def test_the_list_filters_and_pages(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    made = [_start(client, ids["Invoices"], definition=FLOW).json()["id"] for _ in range(3)]
    client.post(f"/api/v1/runs/{made[0]}/cancel", json={}, headers=API)
    listed = client.get(f"/api/v1/workflows/{ids['Invoices']}/runs", headers=API).json()
    assert [item["id"] for item in listed["items"]] == made[::-1] and listed["total"] == 3
    only = client.get(f"/api/v1/workflows/{ids['Invoices']}/runs?status=canceled", headers=API).json()
    assert [item["id"] for item in only["items"]] == [made[0]]
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/runs?status=nonsense", headers=API).status_code == 422
    assert service.PAGE_SIZE == 50
