# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 57 (spec 2026-12-06 unfinished steps; the owner, 6. 12.): what a step still misses — its required fields and
now the credential it needs — told as the workflow is built (POST /api/v1/workflows/{id}/check), not only on a save."""
from __future__ import annotations

import pytest

from flowyard import definitions
from tests._engine import definition, edge, node
from tests._world import API, build, set_role, sign_in


def _missing(flow):
    errors, warnings = definitions.check(flow, full=False)
    return sorted((problem.node_id, problem.field) for problem in errors + warnings if problem.node_id)


def _start(*steps, edges=None):
    first = node("m", "manualTrigger", "Start")
    return definition([first, *steps], edges if edges is not None else [edge("m", step["id"]) for step in steps])


def test_a_step_that_needs_a_credential_and_has_none_is_unfinished():
    smb = node("s", "smb", "Share", {"operation": "list", "path": "/"})
    assert ("s", "share") in _missing(_start(smb))
    smb["credentials"] = {"share": 7}
    assert ("s", "share") not in _missing(_start(smb))


def test_an_optional_or_hidden_slot_and_a_step_turned_off_need_nothing():
    http = node("h", "httpRequest", "Call", {"method": "GET", "url": "https://example.com"})
    crypto = node("c", "crypto", "Hash", {"operation": "hash", "value": "x"})
    notify = node("n", "notify", "Tell", {"channels": "telegram", "text": "hi"})  # e-mail is not chosen
    off = node("o", "ssh", "Off", {"command": "ls"}, settings={"disabled": True})
    found = _missing(_start(http, crypto, notify, off))
    assert not [one for one in found if one[0] in ("h", "c", "o")]
    assert ("n", "telegram") in found and ("n", "smtp") not in found


def test_slots_with_their_own_check_are_not_said_twice():
    mail = node("e", "emailTrigger", "Mail", {"folder": "INBOX"})
    assert [one for one in _missing(definition([mail], [])) if one == ("e", "mailbox")] == [("e", "mailbox")]


@pytest.fixture
def world(client):
    return build(client.app.state.database)


def _check(client, workflow_id, flow):
    return client.post(f"/api/v1/workflows/{workflow_id}/check", json={"definition": flow}, headers=API)


def test_the_check_answers_the_problems_by_step(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    flow = _start(node("h", "httpRequest", "Call", {"method": "GET", "url": ""}),
                  node("s", "smb", "Share", {"operation": "list", "path": "/"}))
    answer = _check(client, ids["Invoices"], flow)
    assert answer.status_code == 200, answer.text
    found = {(one["node_id"], one["field"]) for one in answer.json()["problems"]}
    assert {("h", "url"), ("s", "share")} <= found
    assert all(one["message"] for one in answer.json()["problems"])


def test_a_reader_checks_too_and_a_stranger_does_not(client, world):
    people, ids = world
    sign_in(client, people["otto"])  # no role in Finance: the workflow is not there for him
    assert _check(client, ids["Invoices"], _start()).status_code == 404
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    assert _check(client, ids["Invoices"], _start()).status_code == 200


def test_what_is_no_definition_answers_its_problem(client, world):
    people, ids = world
    sign_in(client, people["mia"])
    answer = _check(client, ids["Invoices"], {"nodes": "x"})
    assert answer.status_code == 200 and answer.json()["problems"][0]["node_id"] is None
