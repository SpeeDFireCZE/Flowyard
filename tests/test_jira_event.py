# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: the step Jira: event is a kind of webhook — its path held as a Webhook's, its token (the step's, never
in the definition) in the address's query, as Jira cannot send a header; a call that Jira Cloud signs is checked by
its HMAC with the same token. The item is Jira's event, its name and the issue's key on top; never the token."""
from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from flowyard import workflow_versions
from flowyard.runs import webhook_tokens
from tests._engine import definition, edge, fields, node
from tests._world import build
from tests.test_webhooks import deploy, runs

EVENT = node("w", "jiraTrigger", "Jira", {"path": "jira-acme", "events": "jira:issue_created", "jql": ""})
FLOW = definition([EVENT, node("s", "set", "Set", fields(("key", "{{ json.issue_key }}")), 200)], [edge("w", "s")])
CALL = {"webhookEvent": "jira:issue_created", "timestamp": 1765190000000, "issue": {"key": "ACME-7", "fields": {}}}


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    deploy(client, people, ids, FLOW)
    with client.app.state.database.session() as db:
        tokens = {environment: webhook_tokens.renew(db, client.app.state.secret_box, people["mia"], ids["Invoices"],
                                                    "w", environment) for environment in ("production", "uat")}
    return client, people, ids, tokens


def signed(body: bytes, secret: str) -> dict[str, str]:
    return {"X-Hub-Signature": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(),
            "Content-Type": "application/json"}


def test_a_call_with_the_step_s_token_runs_the_workflow_with_jira_s_event(world):
    client, _people, _ids, tokens = world
    answer = client.post(f"/webhook/jira-acme?token={tokens['production']}", json=CALL)
    assert answer.status_code == 202
    [run] = runs(client)
    item = run.start_items[0]["json"]
    assert item["event"] == "jira:issue_created" and item["issue_key"] == "ACME-7" and item["issue"]["key"] == "ACME-7"
    assert tokens["production"] not in json.dumps(run.start_items)  # the address's token is never in the run


@pytest.mark.parametrize("given", ["", "fy_wh_wrong", "uat"])
def test_a_wrong_or_missing_token_is_401_and_nothing_runs(world, given):
    client, _people, _ids, tokens = world
    token = tokens["uat"] if given == "uat" else given  # UAT's token does not open production's address
    assert client.post(f"/webhook/jira-acme?token={token}", json=CALL).status_code == 401
    assert runs(client) == []


def test_a_step_set_up_by_hand_is_let_in_by_its_token_whatever_it_signs(world):  # review of plans 69-73, I4
    """Set up by hand, Flowyard knows no signing secret (the token is never one): the token decides; Flowyard's own
    registrations are checked by their secret (test_jira_hooks)."""
    client, _people, _ids, tokens = world
    body = json.dumps(CALL).encode()
    address = f"/webhook/jira-acme?token={tokens['production']}"
    assert client.post(address, content=body, headers=signed(body, "another-secret")).status_code == 202
    assert client.post("/webhook/jira-acme?token=fy_wh_wrong", content=body,
                       headers=signed(body, tokens["production"])).status_code == 401
    [run] = runs(client)
    assert run.start_items[0]["json"]["issue_key"] == "ACME-7"  # the body read for the signature reaches the run


def test_its_path_is_held_as_a_webhook_s(world):
    client, people, ids, _tokens = world
    taken = definition([node("h", "webhookTrigger", "Hook", {"path": "jira-acme", "method": "POST"})], [])
    with client.app.state.database.session() as db, pytest.raises(workflow_versions.DefinitionRefused):
        workflow_versions.save(db, people["otto"], ids["List"], target="uat", base_version=1, definition=taken)


def test_the_events_come_in_groups_for_the_editor_s_picker():
    """Plan 73 (the owner, 8. 12.: a modern list to search and tick): every event in exactly one group, named."""
    from flowyard import nodes
    from flowyard.nodes.services import jira_trigger

    [events] = [param for param in next(one for one in nodes.describe() if one["type"] == "jiraTrigger")["params"]
                if param["name"] == "events"]
    grouped = [value for group in events["choice_groups"] for value in group["values"]]
    assert sorted(grouped) == sorted(jira_trigger.EVENTS) and len(grouped) == len(set(grouped))
    assert [group["label"] for group in events["choice_groups"]][:2] == ["Issues", "Comments"]


def test_run_in_uat_of_a_jira_start_is_a_run_by_hand_not_a_listening_editor(world):  # review of plans 69-73, m7
    """The editor listens on a Webhook's or a Form's test address, never on Jira's: Run in UAT runs Jira: event's
    sample (a made-up event); production is started by Jira's calls only."""
    from flowyard import workflows
    from flowyard.web.workflows import _run_choices

    client, _people, ids, _tokens = world
    with client.app.state.database.session() as db:
        found = _run_choices(db.get(workflows.Workflow, ids["Invoices"]))
    assert found["listen"] is None and found["uat"] and found["by_address"]
