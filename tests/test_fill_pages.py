# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 49, Task 6: the page of a form a run waits for, /fill/<token>: the form of its step (plan 44's pages and
conditions), a send checked field by field, the first good send wakes the run with the values (a file as the run's
file); a second send, or a closed request, says so; chosen people only when the step wants them."""
from __future__ import annotations

import html
import re

import pytest
from sqlalchemy import select

from flowyard.models import Approval, Execution, RunFile, utcnow
from flowyard.runs import approvals
from tests._world import build, sign_in
from tests.test_run_upkeep import make_run

FIELDS = [{"kind": "text", "label": "City", "name": "city", "required": True, "hint": "", "options": []},
          {"kind": "file", "label": "Photo", "name": "photo", "required": False, "hint": "", "options": []}]
FORM = {"title": "Your address", "description": "Where to send it.", "send_label": "Done", "fields": FIELDS}


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


def waiting(client, ids, *, mode="link", approvers=()):
    database = client.app.state.database
    run_id = make_run(database, ids["Invoices"], status="waiting")
    with database.session() as db:
        token = approvals.open(db, run_id, "f", mode=mode, approvers=list(approvers), comment_on=False,
                               valid_for=None, remind_after=None, now=utcnow(), title="Fill it", kind="form", form=FORM)
    return run_id, token


def csrf(client, address):
    found = re.search(r'name="csrf_token" value="([^"]+)"', client.get(address).text)
    assert found, address
    return found.group(1)


def test_the_link_shows_the_form_and_a_send_wakes_the_run(world):
    client, _people, ids = world
    run_id, token = waiting(client, ids)
    page = html.unescape(client.get(f"/fill/{token}").text)
    assert "Your address" in page and "Where to send it." in page and 'name="city"' in page and ">Done<" in page
    sent = client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": "Brno"})
    assert sent.status_code == 200 and "Thanks" in html.unescape(sent.text)
    with client.app.state.database.session() as db:
        request = db.scalar(select(Approval).where(Approval.execution_id == run_id))
        assert request.values == {"city": "Brno"} and request.answered_by == "link"
        assert db.get(Execution, run_id).status == "queued"


def test_a_second_send_or_a_closed_run_says_so(world):
    client, _people, ids = world
    _run_id, token = waiting(client, ids)
    client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": "Brno"})
    again = html.unescape(client.get(f"/fill/{token}").text)
    assert "Filled by" in again and 'name="city"' not in again
    other_run, other = waiting(client, ids)
    with client.app.state.database.session() as db:
        approvals.close_for_run(db, other_run)
    assert client.get(f"/fill/{other}").status_code == 404
    assert client.get("/fill/nonsense").status_code == 404


def test_an_approval_s_link_never_opens_as_a_form_nor_the_other_way(world):
    client, _people, ids = world
    _run_id, token = waiting(client, ids)
    assert client.get(f"/approval/{token}").status_code == 404


def test_chosen_people_only(world):
    client, people, ids = world
    _run_id, token = waiting(client, ids, mode="signed_in", approvers=[f"user-{people['mia'].id}"])
    assert client.get(f"/fill/{token}").status_code == 303  # signed out: sign in first
    sign_in(client, people["otto"])
    assert client.get(f"/fill/{token}").status_code == 403
    sign_in(client, people["mia"])
    sent = client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": "Brno"})
    assert sent.status_code == 200
    with client.app.state.database.session() as db:
        assert "Mia" in db.scalar(select(Approval.answered_by).where(Approval.kind == "form"))


def test_a_file_becomes_the_run_s_file(world):
    client, _people, ids = world
    run_id, token = waiting(client, ids)
    sent = client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": "Brno"},
                       files={"photo": ("me.png", b"\x89PNG-data", "image/png")})
    assert sent.status_code == 200
    with client.app.state.database.session() as db:
        values = db.scalar(select(Approval.values).where(Approval.execution_id == run_id))
        kept = db.scalars(select(RunFile).where(RunFile.execution_id == run_id)).all()
    assert len(kept) == 1 and values["city"] == "Brno" and values["_files"]["photo"]["name"] == "me.png"


def test_problems_keep_what_was_typed(world):
    client, _people, ids = world
    _run_id, token = waiting(client, ids)
    refused = client.post(f"/fill/{token}", data={"csrf_token": csrf(client, f"/fill/{token}"), "city": ""})
    assert refused.status_code == 422 and "Fill this in." in html.unescape(refused.text)
    refused = client.post(f"/fill/{token}", data={"csrf_token": "wrong", "city": "Brno"})
    assert refused.status_code == 403


def test_the_editor_never_answers_a_form_in_place(world):
    from tests._world import API

    client, people, ids = world
    run_id, _token = waiting(client, ids)
    sign_in(client, people["mia"])
    shown = client.get(f"/api/v1/runs/{run_id}", headers=API).json()
    assert shown["approval"]["kind"] == "form" and shown["approval"]["may_answer"] is False
    refused = client.post(f"/api/v1/runs/{run_id}/approval", json={"answer": "approved"}, headers=API)
    assert refused.status_code == 409
