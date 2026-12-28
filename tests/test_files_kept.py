# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 90, task 3: how long the files of its runs stay, in a workflow's Details and in the API."""
from __future__ import annotations

import html
import re

import pytest
from sqlalchemy import select

from flowyard import workflows
from flowyard.models import AuditEvent, Workflow
from tests._world import API, set_role, sign_in
from tests.test_insights_page import details


def kept(client, workflow_id):
    with client.app.state.database.session() as db:
        return db.get(Workflow, workflow_id).files_kept_hours


@pytest.mark.parametrize(("typed", "hours", "shown", "said"), [
    ({"files_kept": "end"}, 0, ("end", "", ""), "Until the run ends"), ({"files_kept": "run"}, None, ("run", "", ""), "As long as the run"),
    ({"files_kept": "time", "files_time": "5", "files_unit": "hours"}, 5, ("time", "5", "hours"), "5 hours after the run ended"),
    ({"files_kept": "time", "files_time": "1", "files_unit": "days"}, 24, ("time", "1", "days"), "1 day after the run ended"),
    ({"files_kept": "time", "files_time": "365", "files_unit": "days"}, 8760, ("time", "365", "days"), "365 days after the run ended")])
def test_an_editor_says_how_long_the_files_stay_and_a_reader_sees_it(world, typed, hours, shown, said):
    client, people, ids = world
    sign_in(client, people["mia"])
    details(client, ids["Invoices"], files_kept="time", files_time="7", files_unit="days")
    answer = details(client, ids["Invoices"], **typed)
    assert answer.status_code == 303 and "saved=workflow_saved" in answer.headers["location"] and kept(client, ids["Invoices"]) == hours
    assert "saved=nothing_changed" in details(client, ids["Invoices"], **typed).headers["location"]
    page = client.get(f"/workflows/{ids['Invoices']}").text
    assert f'<option value="{shown[0]}" selected>' in page
    number = re.search(r'<input[^>]*id="field-files_time"[^>]*>', page).group(0)
    assert (f'value="{shown[1]}"' in number) == bool(shown[1]) and (not shown[2] or f'<option value="{shown[2]}" selected>' in page)
    set_role(client.app.state.database, ids["finance"], people["otto"], "viewer")
    sign_in(client, people["otto"])
    page = html.unescape(client.get(f"/workflows/{ids['Invoices']}").text)
    assert 'id="field-files_kept"' not in page and said in page


def test_what_is_no_time_is_refused_at_its_field_and_what_is_not_sent_stays(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    details(client, ids["Invoices"], files_kept="time", files_time="2", files_unit="days")
    for number, unit in (("", "hours"), ("0", "hours"), ("8761", "hours"), ("366", "days"), ("x", "days"), ("1.5", "days"), ("2", "weeks")):
        refused = details(client, ids["Invoices"], files_kept="time", files_time=number, files_unit=unit)
        field = re.search(r'<input[^>]*id="field-files_time"[^>]*>', refused.text).group(0)
        assert refused.status_code == 422 and 'aria-invalid="true"' in field and (not number or f'value="{number}"' in field), number
    assert details(client, ids["Invoices"]).status_code == 303 and kept(client, ids["Invoices"]) == 48  # a page from before the update
    assert details(client, ids["Invoices"], files_kept="for ever").status_code == 422 and kept(client, ids["Invoices"]) == 48


def test_all_that_is_wrong_in_the_card_is_said_at_once(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    refused = details(client, ids["Invoices"], name=" ", time_saved_minutes="x", files_kept="time", files_time="x", files_unit="days").text
    for name in ("name", "time_saved_minutes", "files_time"):
        assert 'aria-invalid="true"' in re.search(rf'<input[^>]*id="field-{name}"[^>]*>', refused).group(0), name


def test_the_api_says_and_changes_it_and_the_audit_knows(world):
    client, people, ids = world
    sign_in(client, people["mia"])
    address = f"/api/v1/workflows/{ids['Invoices']}"
    assert client.get(address).json()["files_kept_hours"] is None
    assert client.patch(address, json={"files_kept_hours": 0}, headers=API).json()["files_kept_hours"] == 0
    assert client.patch(address, json={"description": "x"}, headers=API).json()["files_kept_hours"] == 0  # left out: as it was
    assert client.patch(address, json={"files_kept_hours": None}, headers=API).json()["files_kept_hours"] is None
    for wrong in (-1, 8761):
        refused = client.patch(address, json={"files_kept_hours": wrong}, headers=API)
        assert refused.status_code == 422 and refused.json()["problems"][0]["field"] == "files_kept_hours"
    with client.app.state.database.session() as db:
        told = [event.details for event in db.scalars(select(AuditEvent).where(AuditEvent.action == "workflow.updated").order_by(AuditEvent.id))
                if "files_kept_hours" in event.details["changed"]]
    assert told[0] == {"changed": ["files_kept_hours"], "files_kept_hours": 0} and told[-1] == {"changed": ["files_kept_hours"], "files_kept_hours": None}


def test_a_copy_keeps_its_files_as_long(world):
    client, people, ids = world
    with client.app.state.database.session() as db:
        db.get(Workflow, ids["Invoices"]).files_kept_hours = 0
    with client.app.state.database.session() as db:
        assert workflows.duplicate(db, people["mia"], ids["Invoices"]).files_kept_hours == 0


def test_a_viewer_and_a_runner_do_not_change_it(world):
    client, people, ids = world
    for role in ("viewer", "runner"):
        set_role(client.app.state.database, ids["finance"], people["otto"], role)
        sign_in(client, people["otto"])
        assert client.patch(f"/api/v1/workflows/{ids['Invoices']}", json={"files_kept_hours": 0}, headers=API).status_code == 403
    assert kept(client, ids["Invoices"]) is None
