# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow (plan 53; TODO of the editor, the owner 5. 12. night): a step's pinned output is
the workflow's, kept on the server for its editors across reloads, never in the browser (a run's data stay out of a
shared computer's storage); an editor may also pin data typed by hand. Runs from the editor take them as before."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from flowyard.models import Execution, PinnedStep, RunFile, Workflow
from tests._world import API, build, set_role, sign_in

OUTPUTS = {"main": [{"json": {"order": 7}}, {"json": {"order": 8}}]}


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def address(ids, node="set1"):
    return f"/api/v1/workflows/{ids['Invoices']}/pins/{node}"


def test_an_editor_pins_and_every_editor_finds_it_after_a_reload(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    answer = client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    assert answer.status_code == 200, answer.text
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json() == {"pins": {"set1": OUTPUTS}, "files": {}}
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json()["pins"] == {"set1": OUTPUTS}
    assert client.delete(address(ids), headers=API).status_code == 204
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json() == {"pins": {}, "files": {}}


def test_a_new_pin_of_a_step_replaces_its_old_one(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    client.put(address(ids), json={"outputs": {"main": [{"json": {"order": 9}}]}}, headers=API)
    with client.app.state.database.session() as db:
        assert [row.outputs for row in db.scalars(select(PinnedStep))] == [{"main": [{"json": {"order": 9}}]}]


def test_who_may_not_edit_reads_but_does_not_pin(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    sign_in(client, people["otto"])  # no role in Finance: the workflow is not there for him
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).status_code == 404
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).status_code == 200
    assert client.put(address(ids), json={"outputs": OUTPUTS}, headers=API).status_code == 403
    assert client.delete(address(ids), headers=API).status_code == 403


@pytest.mark.parametrize("outputs", [[], "x", {"main": "x"}, {"main": [1]}, {"main": [{"json": "x"}]},
                                     {"": [{"json": {}}]}, {"m" * 65: [{"json": {}}]}])
def test_what_is_no_output_of_items_is_refused(client, world, outputs):
    people, ids = world
    sign_in(client, people["mia"])
    assert client.put(address(ids), json={"outputs": outputs}, headers=API).status_code == 422


def test_a_step_s_id_and_the_size_are_limited(client, world, monkeypatch):
    from flowyard.runs import pins

    people, ids = world
    sign_in(client, people["mia"])
    assert client.put(address(ids, "x" * 65), json={"outputs": OUTPUTS}, headers=API).status_code == 422
    monkeypatch.setattr(pins, "MAX_PINNED", 200)
    big = {"main": [{"json": {"text": "y" * 300}}]}
    assert client.put(address(ids), json={"outputs": big}, headers=API).status_code == 422


def test_the_pins_go_with_their_workflow(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    with client.app.state.database.session() as db:
        db.delete(db.get(Workflow, ids["Invoices"]))
    with client.app.state.database.session() as db:
        assert db.scalars(select(PinnedStep)).all() == []


def _pins_of(client, ids):
    return client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json()["pins"]


def test_a_pin_says_which_run_holds_each_of_its_files(client, world):
    """Audit of 24. 12. 2026: the editor led Download to the last run, whichever held the file, and it answered 404. A
    file of another workflow, one that is gone, and an id nobody gave have no run; tens of thousands of ids are no error."""
    people, ids = world
    database = client.app.state.database
    holds, others = (_run_with(database, ids[workflow], "uat", "set1") for workflow in ("Invoices", "Notes"))
    with database.session() as db:
        for file_id, run in (("file-own", holds), ("file-other", others)):
            db.add(RunFile(id=file_id, execution_id=run, name="a.txt", mime="text/plain", size=1, sha256="0" * 64))
    sign_in(client, people["mia"])

    def item(*files):
        return {"json": {}, "binary": {f"f{number}": {"id": found} for number, found in enumerate(files)}}

    answer = client.put(address(ids), json={"outputs": {"main": [item("file-own", "file-other", "gone")]}}, headers=API)
    assert (answer.status_code, answer.json()["files"]) == (200, {"file-own": holds})
    made_up = {"main": [item(*(f"{number}" for number in range(40_000)))]}
    assert client.put(address(ids, "typed"), json={"outputs": made_up}, headers=API).json()["files"] == {}
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json()["files"] == {"file-own": holds}


def test_the_pins_fit_in_a_run_s_request_with_room_for_its_content():
    """Review of plans 51-54, I2: the editor sends every pin in the body of a run (2 MiB at most): pins that fit
    alone but not together would refuse every run from the editor, for good now that they stay."""
    from flowyard.runs import pins
    from flowyard.web import body_limit

    assert pins.MAX_PINNED + 512 * 1024 <= body_limit.MAX_BODY_BYTES


def test_the_size_counts_the_pins_as_a_run_sends_them(client, world, monkeypatch):
    """Together, with the steps' ids (as runs.beside_pins.checked_pins measures them), not each alone."""
    from flowyard.runs import pins

    people, ids = world
    sign_in(client, people["mia"])
    one = {"main": [{"json": {"text": "y" * 50}}]}
    whole = len(json.dumps({"a": one, "b": one}))
    monkeypatch.setattr(pins, "MAX_PINNED", whole - 1)
    assert client.put(address(ids, "a"), json={"outputs": one}, headers=API).status_code == 200
    assert client.put(address(ids, "b"), json={"outputs": one}, headers=API).status_code == 422
    monkeypatch.setattr(pins, "MAX_PINNED", whole)
    assert client.put(address(ids, "b"), json={"outputs": one}, headers=API).status_code == 200


def test_saving_drops_every_pin(client, world):
    """The owner, 11. 12. 2026: pins are for trying the flow out in the editor; a save drops them all, so every step
    works as saved (I3 of plans 51-54 dropped those of steps no longer there only)."""
    people, ids = world
    sign_in(client, people["mia"])
    for node in ("t", "gone"):
        client.put(address(ids, node), json={"outputs": OUTPUTS}, headers=API)
    path = f"/api/v1/workflows/{ids['Invoices']}"
    version = client.get(f"{path}/definition", headers=API).json()["version"]
    definition = {"engine_version": 1, "edges": [], "settings": {}, "nodes": [
        {"id": "t", "name": "Manual trigger", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
         "credentials": {}, "settings": {}}]}
    saved = client.post(f"{path}/save", json={"target": "uat", "base_version": version, "definition": definition},
                        headers=API)
    assert saved.status_code == 200, saved.text
    assert _pins_of(client, ids) == {}
    with client.app.state.database.session() as db:
        from sqlalchemy import select

        from flowyard.models import AuditEvent

        last = db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.unpinned")
                          .order_by(AuditEvent.id.desc())).first()
        assert last.details == {"node_ids": ["gone", "t"], "why": "saved"}


def test_a_pin_made_meanwhile_by_another_is_replaced_not_a_failure(client, world, monkeypatch):
    """M5: two pins of a new step at once (a double click): the second finds the first's row on insert."""
    from flowyard.runs import pins

    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    real, looks = pins._row, iter([None])  # it read before the other's row was there
    monkeypatch.setattr(pins, "_row", lambda *given: next(looks, real(*given)))
    again = client.put(address(ids), json={"outputs": {"main": [{"json": {"order": 9}}]}}, headers=API)
    assert again.status_code == 200, again.text
    monkeypatch.undo()
    assert _pins_of(client, ids) == {"set1": {"main": [{"json": {"order": 9}}]}}


def test_pinning_and_unpinning_are_in_the_audit_log(client, world):
    """M11: the pins are the workflow's, shared by its editors, as a save is."""
    from flowyard.models import AuditEvent

    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    client.delete(address(ids), headers=API)
    with client.app.state.database.session() as db:
        found = [(event.action, event.target_id, event.details) for event in db.scalars(
            select(AuditEvent).where(AuditEvent.action.like("workflow.%pinned")).order_by(AuditEvent.id))]
    assert found == [("workflow.pinned", str(ids["Invoices"]), {"node_id": "set1"}),
                     ("workflow.unpinned", str(ids["Invoices"]), {"node_id": "set1"})]


# Plan 75, task 2 (the owner, 9. 12. 2026): the newest run whose record of a step succeeded with its whole output, for
# Pin the last run's output; any environment; editors only.
def _run_with(database, workflow_id, environment, node, status="success", counts=None, shown=None):
    from flowyard.models import ExecutionStep, utcnow
    from flowyard.runs import records
    from tests._engine import definition

    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, workflow_id), environment=environment,
                             trigger_type="manualTrigger", start_node_id="m", definition=definition([], []),
                             version_number=None, triggered_by=None)
        run.status = "success"
        whole = {name: len(items) for name, items in OUTPUTS.items()}
        db.add(ExecutionStep(execution_id=run.id, position=0, node_id=node, node_name="Set", node_type="set",
                             status=status, started_at=utcnow(), finished_at=utcnow(), duration_ms=1, input=[],
                             input_count=0, input_shown=0, outputs=OUTPUTS, output_counts=counts or whole,
                             outputs_shown=shown or whole))
        db.commit()
        return run.id


def test_the_last_run_s_whole_output_of_a_step_is_found_for_an_editor(client, world):
    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    last = f"{address(ids)}/last-run"
    assert client.get(last, headers=API).json() == {"run": None, "at": None}  # no run gave it yet
    production = _run_with(database, ids["Invoices"], "production", "set1")
    _run_with(database, ids["Invoices"], "uat", "set1", status="error")  # a newer one where it failed
    _run_with(database, ids["Invoices"], "uat", "other")  # a newer one of another step
    answer = client.get(last, headers=API)
    assert answer.status_code == 200 and answer.json()["run"] == production and answer.json()["at"]
    cut = _run_with(database, ids["Invoices"], "uat", "set1", counts={"main": 5}, shown={"main": 2})
    assert client.get(last, headers=API).json()["run"] == production  # a cut output does not pin whole
    newest = _run_with(database, ids["Invoices"], "uat", "set1")
    assert client.get(last, headers=API).json()["run"] == newest and newest > cut


def test_another_run_than_the_one_shown_gives_the_output_too(client, world):
    """The owner, 31. 12. 2026: with a form "the button to pin an earlier run is missing": a step that ran in the editor's last run had only that run's
    output to pin, for a Form start one with nothing filled in."""
    from flowyard.models import ExecutionStep, utcnow

    people, ids = world
    database = client.app.state.database
    sign_in(client, people["mia"])
    last = f"{address(ids)}/last-run"
    sent = _run_with(database, ids["Invoices"], "production", "set1")
    shown = _run_with(database, ids["Invoices"], "uat", "set1")
    with database.session() as db:  # a step of a loop's body: a record a batch, more than are looked at
        db.add_all([ExecutionStep(execution_id=shown, position=place, node_id="set1", node_name="Set", node_type="set", status="success", started_at=utcnow(), finished_at=utcnow(), duration_ms=1,
                                  input=[], input_count=0, input_shown=0, outputs={"main": []}, output_counts={"main": 0}, outputs_shown={"main": 0}) for place in range(2, 62)])
        db.commit()
    assert client.get(last, headers=API).json()["run"] == shown
    assert client.get(f"{last}?other_than={shown}", headers=API).json()["run"] == sent
    assert client.get(f"{last}?other_than={sent}", headers=API).json()["run"] == shown  # one that came since then counts as well
    assert client.get(f"{last}?other_than={2**80}", headers=API).status_code == 422 and client.get(f"{last}?other_than=x", headers=API).status_code == 422
    with database.session() as db:
        db.delete(db.get(Execution, sent))
        db.commit()
    assert client.get(f"{last}?other_than={shown}", headers=API).json() == {"run": None, "at": None}


def test_the_last_run_is_an_editor_s_to_ask(client, world):
    people, ids = world
    _run_with(client.app.state.database, ids["Invoices"], "production", "set1")
    sign_in(client, people["otto"])
    last = f"{address(ids)}/last-run"
    assert client.get(last, headers=API).status_code == 404  # does not see the workflow
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    assert client.get(last, headers=API).status_code == 403


def test_a_step_s_data_and_its_last_run_are_its_last_record_in_a_run(client, world):
    """Review of plans 74-75, M7: a step of a loop's body has a record a batch; the data read is its last one, and the
    last run is one whose last record of the step is whole."""
    from flowyard.models import ExecutionStep, utcnow
    from flowyard.runs import service

    people, ids = world
    database = client.app.state.database
    whole = _run_with(database, ids["Invoices"], "uat", "set1")
    batches = _run_with(database, ids["Invoices"], "uat", "set1")
    with database.session() as db:
        db.add(ExecutionStep(execution_id=batches, position=1, node_id="set1", node_name="Set", node_type="set",
                             status="success", started_at=utcnow(), finished_at=utcnow(), duration_ms=1, input=[],
                             input_count=0, input_shown=0, outputs={"main": []}, output_counts={"main": 9},
                             outputs_shown={"main": 0}))
        db.commit()
        assert service.step_data(db, people["mia"], batches, "set1").position == 1
    sign_in(client, people["mia"])
    assert client.get(f"{address(ids)}/last-run", headers=API).json()["run"] == whole


def test_the_last_run_is_never_another_editor_s_debug_run(client, world):
    """Security review of 1.1.2, M1: a run to a step is its person's (listed nowhere, replaced by their next); another
    editor's is never offered, one's own is."""
    from flowyard.models import Execution

    people, ids = world
    database = client.app.state.database
    shared = _run_with(database, ids["Invoices"], "uat", "set1")
    theirs = _run_with(database, ids["Invoices"], "uat", "set1")
    with database.session() as db:
        run = db.get(Execution, theirs)
        run.debug, run.triggered_by = True, people["otto"].id
        db.commit()
    sign_in(client, people["mia"])
    assert client.get(f"{address(ids)}/last-run", headers=API).json()["run"] == shared
    mine = _run_with(database, ids["Invoices"], "uat", "set1")
    with database.session() as db:
        run = db.get(Execution, mine)
        run.debug, run.triggered_by = True, people["mia"].id
        db.commit()
    assert client.get(f"{address(ids)}/last-run", headers=API).json()["run"] == mine


def test_a_pin_from_a_run_says_which_in_the_audit(client, world):
    """Security review of 1.1.2, M2: a pin of a production run's output outlives the run's keep days; the audit says
    which run and environment it came from."""
    from sqlalchemy import select

    from flowyard.models import AuditEvent

    people, ids = world
    production = _run_with(client.app.state.database, ids["Invoices"], "production", "set1")
    sign_in(client, people["mia"])
    answer = client.put(address(ids), json={"outputs": OUTPUTS, "from_run": production}, headers=API)
    assert answer.status_code == 200
    with client.app.state.database.session() as db:
        details = db.scalars(select(AuditEvent.details).where(AuditEvent.action == "workflow.pinned")).all()[-1]
    assert details == {"node_id": "set1", "from_run": production, "environment": "production"}
