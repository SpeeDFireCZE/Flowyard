# SPDX-License-Identifier: AGPL-3.0-or-later
"""Answering a request of Approval (plan 35, Task 4; spec 2026-12-04-flowyard-approval-design.md, 3): the page of its
link (anyone with it, or only the chosen signed-in people), the API for the editor, the choice of people."""
from __future__ import annotations

import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from flowyard.models import Approval, Execution, GroupMember, Group, Workflow, utcnow
from flowyard.runs import approvals, records
from tests._engine import definition, edge, fields, node
from tests._world import build, events_after, last_event, sign_in

FLOW = definition([node("m", "manualTrigger", "Start"),
                   node("a", "approval", "Approve", {"channels": "ntfy", "title": "Pay Ada?", "text": "Invoice 7"}, 200),
                   node("s", "set", "After", fields(("x", "1")), 400)], [edge("m", "a"), edge("a", "s", "approved")])


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def _request(client, people, ids, *, mode="link", approvers=(), comment_on=False, editor=False, by="mia"):
    """A waiting run of Invoices and its request; the token."""
    database = client.app.state.database
    with database.session() as db:
        run = records.create(db, workflow=db.get(Workflow, ids["Invoices"]), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=FLOW,
                             version_number=None if editor else 1, triggered_by=people[by].id)
        run.status = "waiting"
        token = approvals.open(db, run.id, "a", mode=mode, approvers=list(approvers), comment_on=comment_on,
                               valid_for=timedelta(hours=2), remind_after=None, now=utcnow(), title="Pay Ada?",
                               text="Invoice 7")
        return run.id, token


def _form_token(page: str) -> str:
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def _answer(client, token, answer="approved", comment=None):
    page = client.get(f"/approval/{token}")
    data = {"csrf_token": _form_token(page.text), "answer": answer}
    if comment is not None:
        data["comment"] = comment
    return client.post(f"/approval/{token}", data=data)


def _stored(client, run_id):
    with client.app.state.database.session() as db:
        return db.scalar(select(Approval).where(Approval.execution_id == run_id))


def test_link_mode_answers_without_an_account(world):
    client, people, ids = world
    run_id, token = _request(client, people, ids)
    page = client.get(f"/approval/{token}")
    assert page.status_code == 200 and "Pay Ada?" in page.text and "Invoice 7" in page.text and "Invoices" in page.text
    last = last_event(client.app.state.database)
    answered = _answer(client, token)
    assert answered.status_code == 200 and "Thanks, your answer was taken." in answered.text
    stored = _stored(client, run_id)
    assert (stored.state, stored.answer, stored.answered_by) == ("answered", "approved", "link")
    (event,) = events_after(client.app.state.database, last)
    assert event[0] == "approval.answered" and event[2:4] == ("execution", str(run_id))
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).status == "queued"


def test_signed_in_mode_refuses_anyone_not_chosen(world):
    client, people, ids = world
    database = client.app.state.database
    with database.session() as db:
        team = Group(name="Security", name_key="security", description="")
        db.add(team)
        db.flush()
        db.add(GroupMember(group_id=team.id, user_id=people["otto"].id))
        team_id = team.id
    run_id, token = _request(client, people, ids, mode="signed_in", approvers=[f"user-{people['admin'].id}",
                                                                                f"group-{team_id}"])
    signed_out = client.get(f"/approval/{token}", follow_redirects=False)
    assert signed_out.status_code == 303 and signed_out.headers["location"] == f"/login?next=%2Fapproval%2F{token}"
    sign_in(client, people["mia"])  # she started the run, but was not chosen
    refused = client.get(f"/approval/{token}")
    assert refused.status_code == 403 and "You may not answer this request." in refused.text
    assert "Invoice 7" not in refused.text
    assert client.post(f"/approval/{token}", data={"csrf_token": "x", "answer": "approved"}).status_code == 403
    sign_in(client, people["otto"])  # a member of the chosen group
    assert _answer(client, token, "rejected").status_code == 200
    assert _stored(client, run_id).answered_by == f"Otto ({people['otto'].email})"


def test_a_closed_request_never_shows_its_text(world):
    client, people, ids = world
    run_id, token = _request(client, people, ids)
    _answer(client, token)
    again = client.get(f"/approval/{token}")
    assert "Invoice 7" not in again.text and "Approved" in again.text and "<form" not in again.text.split("<main")[-1]
    with client.app.state.database.session() as db:
        approvals.close_for_run(db, run_id)
    assert "Invoice 7" not in client.get(f"/approval/{token}").text
    unknown = client.get("/approval/" + "x" * 43)
    assert unknown.status_code == 404 and "Invoice" not in unknown.text


def test_the_comment_is_taken_only_when_on_and_at_most_2000_characters(world):
    client, people, ids = world
    run_id, token = _request(client, people, ids)
    assert 'name="comment"' not in client.get(f"/approval/{token}").text
    _answer(client, token, comment="ignored")
    assert _stored(client, run_id).comment is None
    run_id, token = _request(client, people, ids, comment_on=True)
    assert 'name="comment"' in client.get(f"/approval/{token}").text
    assert _answer(client, token, comment="x" * 2001).status_code == 400
    assert _stored(client, run_id).state == "open"
    _answer(client, token, comment="  fine  ")
    assert _stored(client, run_id).comment == "fine"


def test_the_page_refuses_a_post_without_its_token(world):
    client, people, ids = world
    run_id, token = _request(client, people, ids)
    client.get(f"/approval/{token}")
    assert client.post(f"/approval/{token}", data={"csrf_token": "forged", "answer": "approved"}).status_code == 403
    assert _stored(client, run_id).state == "open"


def test_a_request_of_a_trashed_workflow_is_closed(world):
    client, people, ids = world
    _run_id, token = _request(client, people, ids)
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Invoices"]).deleted_at = utcnow()
    page = client.get(f"/approval/{token}")
    assert page.status_code == 404 and "Invoice 7" not in page.text


def test_the_editor_s_runner_answers_through_the_api_and_others_may_not(world):
    client, people, ids = world
    run_id, _token = _request(client, people, ids, editor=True, by="mia")
    headers = {"X-Flowyard": "1"}
    sign_in(client, people["otto"])
    assert client.post(f"/api/v1/runs/{run_id}/approval", json={"answer": "approved"},
                       headers=headers).status_code in (403, 404)
    sign_in(client, people["mia"])
    answered = client.post(f"/api/v1/runs/{run_id}/approval", json={"answer": "approved", "comment": "ok"},
                           headers=headers)
    assert answered.status_code == 200 and _stored(client, run_id).answered_by == f"Mia ({people['mia'].email})"
    assert client.post(f"/api/v1/runs/{run_id}/approval", json={"answer": "rejected"},
                       headers=headers).status_code == 409
    run_id, _token = _request(client, people, ids, editor=False, by="mia")  # a saved version's run: the link only
    assert client.post(f"/api/v1/runs/{run_id}/approval", json={"answer": "approved"},
                       headers=headers).status_code == 403


def test_approvers_lists_people_and_groups(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        db.add(Group(name="Security", name_key="security", description=""))
    sign_in(client, people["mia"])
    found = client.get(f"/api/v1/workflows/{ids['Invoices']}/approvers", headers={"X-Flowyard": "1"}).json()
    values = {choice["value"]: choice["name"] for choice in found["choices"]}
    assert f"user-{people['otto'].id}" in values and any(value.startswith("group-") for value in values)
    assert values[f"user-{people['otto'].id}"].startswith("Otto")


def test_the_run_says_where_it_waits_and_whether_the_viewer_may_answer(world):
    client, people, ids = world
    run_id, _token = _request(client, people, ids, editor=True, by="mia", comment_on=True)
    headers = {"X-Flowyard": "1"}
    sign_in(client, people["mia"])
    assert client.get(f"/api/v1/runs/{run_id}", headers=headers).json()["approval"] == {
        "step": "Approve", "kind": "approval", "may_answer": True, "comment_on": True}
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/editor-run", headers=headers).json()["approval"]["step"] \
        == "Approve"
    sign_in(client, people["owner"])  # sees the run, did not start it
    assert client.get(f"/api/v1/runs/{run_id}", headers=headers).json()["approval"]["may_answer"] is False


def test_an_answered_signed_in_request_names_nobody_to_the_unchosen(world):
    """Review of plans 34-36, minor: who answered was shown to anyone holding the link of a signed-in request."""
    client, people, ids = world
    run_id, token = _request(client, people, ids, mode="signed_in", approvers=[f"user-{people['admin'].id}"])
    with client.app.state.database.session() as db:
        approvals.answer(db, _stored(client, run_id).id, answer="approved", by="Adam (adam@example.com)",
                         comment=None, now=utcnow())
    assert client.get(f"/approval/{token}", follow_redirects=False).status_code == 303
    sign_in(client, people["mia"])
    page = client.get(f"/approval/{token}")
    assert page.status_code == 403 and "Adam" not in page.text
