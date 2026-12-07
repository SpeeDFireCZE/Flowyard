# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 30, Task 3 (the owner, 3. 12.): a workflow's saved versions listed (number, who, when, where), the last N kept
(Settings → Runs, 50 by default, 0 = all), and the upkeep never deletes the version in UAT or production, the
newest, nor one a run still names."""
from __future__ import annotations

from sqlalchemy import select

from flowyard import instance_settings, workflow_versions, workflows
from flowyard.models import WorkflowVersion, utcnow
from flowyard.runs import records, upkeep
from tests._engine import definition, node
from tests._world import API, build, sign_in


def flow(value):
    return definition([node("m", "manualTrigger", "Start"), node("s", "set", "Set",
                                                                {"fields": [{"name": "v", "value": str(value)}]}, 200)],
                      [{"from": "m", "output": "main", "to": "s", "input": "main"}])


def saved(database, person, workflow_id, count, target="uat", start=0):
    for n in range(start, start + count):  # each content of its own: the same content saves no new version
        with database.session() as db:
            newest = workflow_versions.latest(db, person, workflow_id)[0].number
            workflow_versions.save(db, person, workflow_id, target=target, base_version=newest, definition=flow(n))


def numbers(database, workflow_id):
    with database.session() as db:
        return sorted(db.scalars(select(WorkflowVersion.number).where(WorkflowVersion.workflow_id == workflow_id)))


def test_the_versions_are_listed_with_who_when_and_where(client):
    people, ids = build(client.app.state.database)
    database = client.app.state.database
    saved(database, people["mia"], ids["Invoices"], 2)
    saved(database, people["mia"], ids["Invoices"], 1, target="production", start=10)
    sign_in(client, people["mia"])
    found = client.get(f"/api/v1/workflows/{ids['Invoices']}/versions", headers=API).json()["versions"]
    assert [(v["number"], v["uat"], v["production"], v["saved_by"]) for v in found[:3]] == \
        [(4, False, True, "Mia"), (3, True, False, "Mia"), (2, False, False, "Mia")]
    assert all(v["saved_at"] for v in found)
    sign_in(client, people["otto"])  # who does not see it
    assert client.get(f"/api/v1/workflows/{ids['Invoices']}/versions", headers=API).status_code == 404


def test_the_upkeep_keeps_the_last_n_and_every_version_in_use(database):
    people, ids = build(database)
    with database.session() as db:
        instance_settings.set(db, "runs.versions_kept", "3")
    workflow_id = ids["Invoices"]
    saved(database, people["mia"], workflow_id, 1, target="production")  # version 2 in production
    saved(database, people["mia"], workflow_id, 6, start=10)  # 3..8; 8 in UAT
    with database.session() as db:
        run = records.create(db, workflow=db.get(workflows.Workflow, workflow_id), environment="uat",
                             trigger_type="manualTrigger", start_node_id="m", definition=flow(0), version_number=4,
                             triggered_by=None)
        run.status = "success"
    upkeep.delete_old_versions(database)
    assert numbers(database, workflow_id) == [2, 4, 6, 7, 8]  # production, a run's, the last three (8 in UAT too)
    with database.session() as db:
        instance_settings.set(db, "runs.versions_kept", "0")  # all
    saved(database, people["mia"], workflow_id, 1, start=20)
    upkeep.delete_old_versions(database)
    assert numbers(database, workflow_id) == [2, 4, 6, 7, 8, 9]


def test_versions_kept_is_a_setting_of_runs():
    assert instance_settings.RUN_LIMITS["runs.versions_kept"] == (50, 0, 100_000)


def test_a_failing_version_upkeep_leaves_the_rest_of_the_round(client, monkeypatch):
    """Review M6: the upkeep of versions has its own try."""
    from flowyard.runs import webhook_tests

    def broken(_database):
        raise RuntimeError("versions")

    cleared = []
    monkeypatch.setattr(upkeep, "delete_old_versions", broken)
    monkeypatch.setattr(webhook_tests, "clear_expired", lambda db, now: cleared.append(now))
    upkeep.Upkeep(client.app.state.database, None)._round(utcnow())
    assert cleared
