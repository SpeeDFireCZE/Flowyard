# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 66: a definition with steps of version 1 (fixed boxes) is converted to version 2 (rows) wherever it comes in:
the migration of the stored versions, drafts and test listens, the import of an exported file, a save, a draft, a run
by hand, and a run's copy given out by the API. So a workflow, a file or a run of before opens and runs as before."""
from __future__ import annotations

import copy

from alembic import command
from sqlalchemy import column, insert, table

from flowyard import workflow_drafts, workflow_files, workflow_versions
from flowyard.db import Database
from flowyard.models import Execution, WorkflowDraft, WorkflowVersion, utcnow
from tests._engine import definition, edge, node
from tests._world import API, build, sign_in
from tests.test_migrations import _migrate

OLD = definition([node("m", "manualTrigger", "Start"), node("s", "sort", "Sort", {"field1": "total",
                                                                                 "direction1": "desc"}, 200)],
                 [edge("m", "s")])


def _sort_of(found):
    sort = next(one for one in found["nodes"] if one["id"] == "s")
    return sort["type_version"], sort["params"]


V2 = (2, {"order": [{"field": "total", "direction": "desc"}]})


def test_the_migration_converts_the_stored_versions_and_drafts(database_url):
    database = Database(database_url)
    people, ids = build(database)
    database.dispose()
    _migrate(database_url, command.downgrade, "0051")
    database = Database(database_url)
    try:
        with database.session() as db:
            db.add(WorkflowVersion(workflow_id=ids["Invoices"], number=7, definition=copy.deepcopy(OLD),
                                   saved_by=people["mia"].id))
            # the columns of that version alone: the model has those of today
            columns = [WorkflowDraft.__table__.c[name] for name in ("workflow_id", "user_id", "base_version", "definition",
                                                                    "updated_at")]
            db.execute(insert(table("workflow_drafts", *(column(one.name, one.type) for one in columns))).values(
                workflow_id=ids["Invoices"], user_id=people["mia"].id, base_version=1, definition=copy.deepcopy(OLD),
                updated_at=utcnow()))
            db.commit()
    finally:
        database.dispose()
    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    try:
        with database.session() as db:
            version = db.query(WorkflowVersion).filter_by(workflow_id=ids["Invoices"], number=7).one()
            draft = db.query(WorkflowDraft).filter_by(workflow_id=ids["Invoices"]).one()
            assert _sort_of(version.definition) == V2 and _sort_of(draft.definition) == V2
    finally:
        database.dispose()


def test_an_exported_file_of_version_1_is_imported_in_version_2():  # Review Focus 2
    name, found = workflow_files.read_file({"kind": workflow_files.KIND, "format": workflow_files.FORMAT,
                                            "name": "Old", "definition": copy.deepcopy(OLD)})
    assert name == "Old" and _sort_of(found) == V2


def test_a_save_and_a_draft_of_version_1_are_kept_in_version_2(client):
    database = client.app.state.database
    people, ids = build(database)
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1,
                               definition=copy.deepcopy(OLD))
        workflow_drafts.put(db, people["mia"], ids["Invoices"], base_version=2, definition=copy.deepcopy(OLD))
        draft = db.query(WorkflowDraft).filter_by(workflow_id=ids["Invoices"]).one()
        newest = db.query(WorkflowVersion).filter_by(workflow_id=ids["Invoices"]).order_by(
            WorkflowVersion.number.desc()).first()
        assert _sort_of(newest.definition) == V2 and _sort_of(draft.definition) == V2


def test_a_run_by_hand_of_version_1_runs_and_its_copy_is_given_in_version_2(client):
    database = client.app.state.database
    people, ids = build(database)
    sign_in(client, people["mia"])
    answer = client.post(f"/api/v1/workflows/{ids['Invoices']}/runs", json={"definition": OLD}, headers=API)
    assert answer.status_code in (200, 201, 202), answer.text
    run_id = answer.json()["id"]
    with database.session() as db:
        assert _sort_of(db.get(Execution, run_id).definition) == V2
        db.get(Execution, run_id).definition = copy.deepcopy(OLD)  # a run of before, its copy in version 1
        db.commit()
    given = client.get(f"/api/v1/runs/{run_id}", headers=API).json()
    assert _sort_of(given["definition"]) == V2


def test_0054_gives_the_stored_switches_their_conditions(database_url):  # plan 76
    from flowyard.models import WorkflowVersion as Version

    database = Database(database_url)
    people, ids = build(database)
    database.dispose()
    _migrate(database_url, command.downgrade, "0053")
    database = Database(database_url)
    switch = {"id": "w", "name": "Kind", "type": "switch", "type_version": 2, "position": [0, 0], "credentials": {},
              "settings": {}, "params": {"value": "x", "cases": [{"id": "1", "value": "a"}]}}
    try:
        with database.session() as db:
            db.add(Version(workflow_id=ids["Invoices"], number=9, saved_by=people["mia"].id,
                           definition=definition([switch], [])))
    finally:
        database.dispose()
    _migrate(database_url, command.upgrade, "head")
    database = Database(database_url)
    try:
        with database.session() as db:
            stored = db.query(Version).filter_by(workflow_id=ids["Invoices"], number=9).one().definition
        [node] = stored["nodes"]
        assert node["type_version"] == 3 and node["params"]["cases"] == [{"id": "1", "operator": "equals",
                                                                          "value": "a"}]
    finally:
        database.dispose()
