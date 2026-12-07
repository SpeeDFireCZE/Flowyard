# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pinned data kept with the workflow (plan 53; TODO of the editor, the owner 5. 12. night): a step's pinned output is
the workflow's, kept on the server for its editors across reloads, never in the browser (a run's data stay out of a
shared computer's storage); an editor may also pin data typed by hand. Runs from the editor take them as before."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from flowyard.models import PinnedStep, Workflow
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
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json() == {"pins": {"set1": OUTPUTS}}
    set_role(client.app.state.database, ids["finance"], people["otto"], "editor")
    sign_in(client, people["otto"])
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json()["pins"] == {"set1": OUTPUTS}
    assert client.delete(address(ids), headers=API).status_code == 204
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/pins", headers=API).json() == {"pins": {}}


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


def test_the_pins_fit_in_a_run_s_request_with_room_for_its_content():
    """Review of plans 51-54, I2: the editor sends every pin in the body of a run (2 MiB at most): pins that fit
    alone but not together would refuse every run from the editor, for good now that they stay."""
    from flowyard.runs import pins
    from flowyard.web import body_limit

    assert pins.MAX_PINNED + 512 * 1024 <= body_limit.MAX_BODY_BYTES


def test_the_size_counts_the_pins_as_a_run_sends_them(client, world, monkeypatch):
    """Together, with the steps' ids (as runs.service._pins measures them), not each alone."""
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


def test_saving_drops_the_pins_of_steps_no_longer_there(client, world):
    """I3: a step deleted leaves no pin behind to eat the limit, where nobody could unpin it."""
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
    assert _pins_of(client, ids) == {"t": OUTPUTS}


def test_a_pin_made_meanwhile_by_another_is_replaced_not_a_failure(client, world, monkeypatch):
    """M5: two pins of a new step at once (a double click): the second finds the first's row on insert."""
    from flowyard.runs import pins

    people, ids = world
    sign_in(client, people["mia"])
    client.put(address(ids), json={"outputs": OUTPUTS}, headers=API)
    monkeypatch.setattr(pins, "_row", lambda *_args: None)  # it read before the other's row was there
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
