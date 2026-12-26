# SPDX-License-Identifier: AGPL-3.0-or-later
"""The trash (design of the trash, T1-T7): a deleted workflow or team project goes to the trash,
where nobody sees it any more (lists, pages, the API, keys, counts, tags, the choices of a key); a
workflow goes there switched off and out of production. The owners and admins of the instance see
the trash, restore from it (a workflow only into a live project, a project only under a free name)
and empty it, by hand or after the days they set.

The people and workflows are those of tests/_world.py: Olivia owns the instance, Adam is an admin,
Mia and Otto are members; Finance is a team project (Mia an owner too) holding Invoices."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select

from flowyard import api_keys, key_selection, projects, roles, trash, workflow_tags, workflows
from flowyard.models import AuditEvent, Project, User, Workflow, WorkflowVersion, utcnow
from tests._world import build


@pytest.fixture
def world(client):
    return client, *build(client.app.state.database)


def session(client):
    return client.app.state.database.session()


def deploy(db, workflow_id: int) -> None:
    """Invoices in production and switched on, as a running workflow would be."""
    workflow = db.get(Workflow, workflow_id)
    workflow.production_version_id = workflow.uat_version_id
    workflow.production_active = workflow.uat_active = True
    db.flush()


def test_a_deleted_workflow_goes_to_the_trash_switched_off(world):
    client, people, ids = world
    with session(client) as db:
        deploy(db, ids["Invoices"])
        workflows.delete(db, db.get(User, people["mia"].id), ids["Invoices"])
        db.commit()
        stored = db.get(Workflow, ids["Invoices"])
        assert stored is not None and stored.deleted_at is not None and stored.deleted_by == people["mia"].id
        assert (stored.production_active, stored.uat_active, stored.production_version_id) == (False, False, None)
        kept = db.scalar(select(func.count()).select_from(WorkflowVersion).where(
            WorkflowVersion.workflow_id == ids["Invoices"]))
        assert kept  # kept: its UAT can go to production again after a restore
        event = db.scalar(select(AuditEvent).where(AuditEvent.action == "workflow.trashed"))
        assert event is not None and event.details["production_version"] is not None


def test_nobody_sees_what_is_in_the_trash(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        db.commit()
        for person in ("owner", "admin", "mia"):
            viewer = db.get(User, people[person].id)
            listed = workflows.list_visible(db, viewer, workflows.Filters()).items
            assert ids["Invoices"] not in [w.id for w in listed], person
            with pytest.raises(projects.NotFound):
                workflows.get_visible(db, viewer, ids["Invoices"])
        assert projects.counts(db, olivia)[ids["finance"]] == 0
        assert projects.workflow_count(db, ids["finance"]) == 0
        assert "money" not in workflow_tags.visible_tags(db, olivia)  # Invoices' own tag
        offered = api_keys.selectable(db, olivia, "service")
        assert all(w.id != ids["Invoices"] for project in offered for w in project.workflows)


def test_a_deleted_project_goes_to_the_trash_and_frees_its_name(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])  # empty now: the workflow in the trash does not hold it
        db.commit()
        assert db.get(Project, ids["finance"]).deleted_at is not None
        assert ids["finance"] not in [p.id for p in projects.visible_projects(db, olivia)]
        with pytest.raises(projects.NotFound):
            projects.get_visible(db, olivia, ids["finance"])
        again = projects.create_team(db, olivia, name="Finance", color="#7db2ff", description="")
        assert again.id != ids["finance"]
        assert db.scalar(select(AuditEvent.id).where(AuditEvent.action == "project.trashed")) is not None


def test_the_trash_lists_for_the_owners_and_admins_only(world):
    client, people, ids = world
    with session(client) as db:
        workflows.delete(db, db.get(User, people["mia"].id), ids["Invoices"])
        items = trash.list_trash(db, db.get(User, people["admin"].id))
        assert [(item.kind, item.name, item.project_name, item.deleted_by_name) for item in items] == [
            ("workflow", "Invoices", "Finance", "Mia")]
        assert items[0].purge_at - items[0].deleted_at == timedelta(days=30)
        with pytest.raises(roles.Forbidden):
            trash.list_trash(db, db.get(User, people["mia"].id))


def test_a_restored_workflow_comes_back_switched_off(world):
    client, people, ids = world
    with session(client) as db:
        deploy(db, ids["Invoices"])
        workflows.delete(db, db.get(User, people["mia"].id), ids["Invoices"])
        trash.restore(db, db.get(User, people["admin"].id), "workflow", ids["Invoices"])
        db.commit()
        stored = db.get(Workflow, ids["Invoices"])
        assert stored.deleted_at is None and stored.production_version_id is None and not stored.production_active
        assert workflows.get_visible(db, db.get(User, people["mia"].id), ids["Invoices"]).id == ids["Invoices"]


def test_a_workflow_of_a_project_in_the_trash_waits_for_its_project(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        with pytest.raises(projects.Invalid) as refused:
            trash.restore(db, olivia, "workflow", ids["Invoices"])
        assert refused.value.problems[0].message == trash.PROJECT_FIRST
        trash.restore(db, olivia, "project", ids["finance"])
        trash.restore(db, olivia, "workflow", ids["Invoices"])
        assert db.get(Workflow, ids["Invoices"]).deleted_at is None


def test_a_project_comes_back_only_under_a_free_name(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        projects.create_team(db, olivia, name="finance", color="#7db2ff", description="")
        with pytest.raises(projects.Invalid) as refused:
            trash.restore(db, olivia, "project", ids["finance"])
        assert refused.value.problems[0].message == trash.NAME_TAKEN


def test_purged_by_hand_is_gone_for_good(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        trash.purge(db, olivia, "project", ids["finance"])  # with the workflows of it in the trash
        db.commit()
        assert db.get(Project, ids["finance"]) is None and db.get(Workflow, ids["Invoices"]) is None
        assert {e for e in db.scalars(select(AuditEvent.action)) if e.endswith(".purged")} == \
            {"workflow.purged", "project.purged"}


def test_what_stayed_longer_than_the_days_goes(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        trash.set_retention_days(db, olivia, 7, ip=None)
        workflows.delete(db, olivia, ids["Invoices"])
        workflows.delete(db, olivia, ids["Plan"])
        db.get(Workflow, ids["Plan"]).deleted_at = utcnow() - timedelta(days=8)
        db.commit()
    assert trash.empty(client.app.state.database, None, client.app.state.secret_box) == (1, [])
    with session(client) as db:
        assert db.get(Workflow, ids["Plan"]) is None and db.get(Workflow, ids["Invoices"]) is not None
    with pytest.raises(ValueError):
        with session(client) as db:
            trash.set_retention_days(db, db.get(User, people["owner"].id), 0, ip=None)


def test_a_key_limited_to_a_workflow_in_the_trash_reads_nothing_of_it(world):
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        key, _token = api_keys.create_service(db, olivia, name="K", scopes=["*"], workflow_ids=[ids["Invoices"]])
        workflows.delete(db, olivia, ids["Invoices"])
        assert key_selection.limit_of(db, key).workflows == frozenset({ids["Invoices"]})  # kept for a restore
        reader = db.get(User, people["owner"].id)
        reader.key_limit = key_selection.limit_of(db, key)  # as a request with the key would read
        assert workflows.list_visible(db, reader, workflows.Filters()).items == []


# --- after the final review ----------------------------------------------------------------------

def test_nothing_goes_into_a_project_in_the_trash(world):
    """I2: create, duplicate and move refuse a project in the trash, as if it were not there."""
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        for attempt in (lambda: workflows.create(db, olivia, name="New", project_id=ids["finance"]),
                        lambda: workflows.move(db, olivia, ids["Plan"], ids["finance"])):
            with pytest.raises(projects.NotFound):
                attempt()


def test_a_live_workflow_keeps_its_project_from_going_for_good(world):
    """I2: should a live workflow be in a project in the trash (a race the locks now prevent), the
    project is not deleted for good with it: the purge is refused and the cleaner leaves it."""
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        db.get(Project, ids["finance"]).deleted_at = utcnow() - timedelta(days=90)
        db.commit()
        with pytest.raises(projects.Invalid):
            trash.purge(db, olivia, "project", ids["finance"])
    assert trash.empty(client.app.state.database, None, client.app.state.secret_box) == (0, [])
    with session(client) as db:
        assert db.get(Workflow, ids["Invoices"]) is not None and db.get(Project, ids["finance"]) is not None


def test_the_trash_names_where_a_workflow_goes_back_and_what_a_project_takes(world):
    """M4, M5: a personal project's workflow says whose project; a project says how many of its
    workflows go with it."""
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Notes"])
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        items = {item.name: item for item in trash.list_trash(db, olivia)}
        assert items["Notes"].project_name == "Personal: Mia"
        assert items["Finance"].workflows_inside == 1


def test_a_purge_records_once(world, monkeypatch):
    """M6: a purge that found the row gone meanwhile (another admin, another process) records
    nothing more."""
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Notes"])
        db.commit()
        workflow = db.get(Workflow, ids["Notes"])
        db.execute(delete(Workflow).where(Workflow.id == ids["Notes"]))  # gone meanwhile
        with pytest.raises(projects.NotFound):
            trash._purge(db, olivia, workflow, None, None)
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "workflow.purged")) == 0


def test_a_restore_that_meets_a_new_name_is_refused(world, monkeypatch):
    """M6: a team project made under the name between the check and the restore: the unique index
    answers, and the restore ends as NAME_TAKEN, not as an error."""
    client, people, ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        workflows.delete(db, olivia, ids["Invoices"])
        projects.delete(db, olivia, ids["finance"])
        projects.create_team(db, olivia, name="Finance", color="#7db2ff", description="")
        monkeypatch.setattr(projects, "team_name_taken", lambda *_args, **_more: False)  # the check passed before the new one came
        with pytest.raises(projects.Invalid) as refused:
            trash.restore(db, olivia, "project", ids["finance"])
        assert refused.value.problems[0].message == trash.NAME_TAKEN


def test_a_workflow_made_while_its_project_goes_to_the_trash_is_refused(world):
    """I2 for real: the project goes to the trash in one request (not committed yet) while another
    makes a workflow in it. The second waits for the first (lock_live) and then finds the project
    in the trash: nothing live is left behind in it."""
    import threading

    client, people, _ids = world
    with session(client) as db:
        olivia = db.get(User, people["owner"].id)
        empty = projects.create_team(db, olivia, name="Short-lived", color="#7db2ff", description="").id
        db.commit()
    outcome: list[str] = []

    def make() -> None:
        try:
            with session(client) as other:
                workflows.create(other, other.get(User, people["owner"].id), name="Late", project_id=empty)
                other.commit()
                outcome.append("made")
        except Exception as error:  # the test shows what happened
            outcome.append(type(error).__name__)

    thread = threading.Thread(target=make)
    with session(client) as db:
        projects.delete(db, db.get(User, people["owner"].id), empty)
        thread.start()
        thread.join(1)  # it waits for this transaction
        db.commit()
    thread.join(30)
    assert outcome == ["NotFound"], outcome
    with session(client) as db:
        assert db.scalar(select(func.count()).select_from(Workflow).where(Workflow.project_id == empty)) == 0
