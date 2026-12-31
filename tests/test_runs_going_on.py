# SPDX-License-Identifier: AGPL-3.0-or-later
"""What runs now, in Settings → Runs (the owner, 30. 12. 2026: "so that the admin sees the running flows and can turn one off"; plan 97)."""
from __future__ import annotations

import dataclasses
import re
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from flowyard.models import AuditEvent, Execution, Workflow, utcnow
from flowyard.runs import going, records
from tests._engine import definition, edge, node
from tests._world import build, sign_in
from tests.conftest import form_token

FLOW = definition([node("m", "manualTrigger", "Start"), node("w", "wait", "Wait for the export", {"seconds": 5}, 200)], [edge("m", "w")])
PAGE = "/settings?section=runs"


@pytest.fixture
def world(client):
    """Runs in every state, of a team's workflow and of a person's own."""
    people, ids = build(client.app.state.database)
    now = utcnow()
    with client.app.state.database.session() as db:
        def run(name, who, status, ago, **more):
            made = records.create(db, workflow=db.get(Workflow, ids[name]), environment="uat", trigger_type="manualTrigger", start_node_id="m",
                                  definition=FLOW, version_number=None, triggered_by=people[who].id)
            made.status, made.queued_at = status, now - timedelta(seconds=ago)
            if status != "queued":
                made.started_at = made.resumed_at = made.queued_at
            for key, value in more.items():
                setattr(made, key, value)
            db.flush()
            return made.id
        found = {"long": run("Invoices", "mia", "running", 725, worker_id="other-server-1", lease_until=now + timedelta(minutes=1)),
                 "young": run("Invoices", "mia", "running", 3, worker_id="other-server-2", lease_until=now + timedelta(minutes=1)),
                 "late": run("Invoices", "mia", "queued", 2), "first": run("Invoices", "mia", "queued", 50),
                 "asks": run("Invoices", "mia", "waiting", 900), "over": run("Invoices", "mia", "success", 1000)}
        records.add_step(db, found["long"], {"position": 0, "node_id": "m", "node_name": "Start", "node_type": "manualTrigger", "status": "success", "started_at": now,
                                             "finished_at": now, "duration_ms": 1, "input": [], "input_count": 0, "input_shown": 0, "outputs": {"main": []},
                                             "output_counts": {"main": 0}, "outputs_shown": {"main": 0}, "error": None})
    return client, people, ids, found


def test_what_runs_and_what_waits_for_a_place_the_oldest_first(world):
    client, _people, ids, found = world
    with client.app.state.database.session() as db:
        now = going.on(db, held=lambda run_id: ("Wait for the export", 12.0) if run_id == found["young"] else None)
        assert [one.id for one in now.rows] == [found["long"], found["young"], found["first"], found["late"]]
        assert (now.running, now.queued) == (2, 2)
        long, young, first, _late = now.rows
        assert (long.workflow, long.workflow_id, long.starter) == ("Invoices", ids["Invoices"], "Mia") and 720 <= long.seconds <= 760
        assert (long.step, long.is_after, young.step, young.is_after, first.step) == ("Start", True, "Wait for the export", False, None)  # another server tells no more
        few = going.on(db, held=lambda _id: None, most=3)
        assert len(few.rows) == 3 and few.queued == 2  # all are counted


def test_the_card_shows_them_to_an_admin_who_stops_one(world):
    client, people, _ids, found = world
    sign_in(client, people["owner"])
    page = client.get(PAGE).text
    assert "Running now" in page and page.index(f'data-run-now="{found["long"]}"') < page.index(f'data-run-now="{found["first"]}"')
    assert "Invoices" in page and "12 min" in page and f'data-run-now="{found["asks"]}"' not in page and f'data-run-now="{found["over"]}"' not in page
    assert page.count('aria-label="Stop… Invoices"') == 8  # a button and, without JavaScript, a link at each: which one it stops
    token = form_token(client, PAGE)
    for name, status, saved in (("long", "running", "run_stopping"), ("first", "canceled", "run_canceled")):  # the one that runs is asked, the one in the queue ends at once
        answer = client.post(f"/settings/runs/{found[name]}/stop", data={"csrf_token": token}, follow_redirects=False)
        assert (answer.status_code, answer.headers["location"]) == (303, f"{PAGE}&saved={saved}#running-now")
        with client.app.state.database.session() as db:
            run = db.get(Execution, found[name])
            assert (run.status, run.cancel_requested) == (status, True)
            audited = db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.run_canceled").order_by(AuditEvent.id.desc())).first()
            assert audited.details["run"] == found[name]
    now = client.get("/settings/runs/now")
    assert now.status_code == 200 and f'data-run-now="{found["first"]}"' not in now.text and "Stopping…" in now.text and "<html" not in now.text
    answer = client.post(f"/settings/runs/{found['over']}/stop", data={"csrf_token": token}, follow_redirects=False)
    assert answer.headers["location"] == f"{PAGE}&saved=run_ended#running-now"
    assert client.post("/settings/runs/999999/stop", data={"csrf_token": token}).status_code == 404


def test_nobody_but_an_admin_sees_or_stops_them_there(world):
    client, people, _ids, found = world
    sign_in(client, people["mia"])
    assert client.get("/settings/runs/now", follow_redirects=False).status_code == 403
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/account").text)[1]
    assert client.post(f"/settings/runs/{found['long']}/stop", data={"csrf_token": token}, follow_redirects=False).status_code == 403
    with client.app.state.database.session() as db:
        assert db.get(Execution, found["long"]).cancel_requested is False


def test_an_admin_stops_a_run_of_somebody_s_own_project(world):
    client, people, ids, _found = world
    with client.app.state.database.session() as db:
        own = db.get(Workflow, ids["Notes"])
        assert own.project.kind == "personal" and own.project.owner_user_id != people["owner"].id
        made = records.create(db, workflow=own, environment="uat", trigger_type="manualTrigger", start_node_id="m", definition=FLOW, version_number=None,
                              triggered_by=own.project.owner_user_id)
        run_id = made.id
    sign_in(client, people["owner"])
    assert f'data-run-now="{run_id}"' in client.get("/settings/runs/now").text
    client.post(f"/settings/runs/{run_id}/stop", data={"csrf_token": form_token(client, PAGE)})
    with client.app.state.database.session() as db:
        assert db.get(Execution, run_id).status == "canceled"


def test_a_run_of_a_workflow_in_the_trash_is_stopped_too(world):
    """It goes on to its end there and holds its place; the workflow is found nowhere else."""
    client, people, ids, found = world
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Invoices"]).deleted_at = utcnow()
    sign_in(client, people["owner"])
    now = client.get("/settings/runs/now").text
    assert f'data-run-now="{found["long"]}"' in now and f'/runs/{found["long"]}"' not in now.replace("/settings/runs/", "")
    answer = client.post(f"/settings/runs/{found['long']}/stop", data={"csrf_token": form_token(client, PAGE)}, follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"].endswith("saved=run_stopping#running-now")
    with client.app.state.database.session() as db:
        assert db.get(Execution, found["long"]).cancel_requested is True


def test_the_card_says_which_run_it_stops_and_for_how_long_it_goes_on(world):
    client, people, _ids, found = world
    with client.app.state.database.session() as db:
        db.get(Execution, found["long"]).started_at = datetime(2026, 12, 30, 8, 15, 5, tzinfo=UTC)
    sign_in(client, people["owner"])
    page = client.get("/settings/runs/now").text
    [dialog] = re.findall(rf'<dialog[^>]*id="stop-run-{found["long"]}".*?</dialog>', page, re.S)
    assert "Run 12/30/2026, 08:15:05 AM. What it has done stays done." in dialog  # several of one workflow may go on
    assert re.search(r">[3-9] s<", page) and not re.search(r"\d\.0 s", page)  # whole seconds, and no more is said


def test_more_runs_than_the_card_holds_are_counted(world, monkeypatch):
    client, people, _ids, _found = world
    sign_in(client, people["owner"])
    monkeypatch.setattr(going, "MOST", 1)
    on = going.on
    monkeypatch.setattr(going, "on", lambda db, held, most=1: on(db, held, most))
    assert "And 3 more." in client.get("/settings/runs/now").text
    # one that was queued between the count and the list: "And -1 more." stood there
    monkeypatch.setattr(going, "on", lambda db, held: dataclasses.replace(on(db, held), running=1, queued=1))
    assert "more." not in client.get("/settings/runs/now").text


def test_without_javascript_the_card_is_loaded_again_by_a_link(world):
    """The link had the address of the page itself, but for the place in it: the browser went there and asked for nothing."""
    client, people, ids, _found = world
    sign_in(client, people["owner"])
    for address, place in ((PAGE, "running-now"), (f"/workflows/{ids['Invoices']}", "runs")):
        links = [re.search(rf'href="([^"]+)#{place}">Refresh<', client.get(address).text)[1].replace("&amp;", "&")]
        assert client.get(links[0]).status_code == 200
        links.append(re.search(rf'href="([^"]+)#{place}">Refresh<', client.get(links[0]).text)[1].replace("&amp;", "&"))
        assert len({address, *links}) == 3 and all(one.startswith(address) for one in links)


def test_nothing_runs(client):
    people, _ids = build(client.app.state.database)
    sign_in(client, people["owner"])
    assert "Nothing runs now." in client.get("/settings/runs/now").text
