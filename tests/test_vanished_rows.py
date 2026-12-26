# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow or project that another request deletes between the visibility check and the write
is NotFound, as if the check had come a moment later: never a database error (IntegrityError,
StaleDataError) and never an audit event for a change that did not happen. The session stays
usable afterwards. Each case deletes the row right after a step that runs between the check and
the write (tests._world.delete_meanwhile)."""
import pytest
from sqlalchemy import select

from flowyard import instance_settings, projects, workflows
from flowyard.models import Project, Tag, Workflow
from tests._world import delete_meanwhile, events_after, last_event
from tests.test_credentials import world  # noqa: F401 - the fixture


def _refused(database, call) -> None:
    """`call(db)` raises NotFound, and the same session can still read afterwards."""
    with database.session() as db:
        with pytest.raises(workflows.NotFound):
            call(db)
        assert db.scalar(select(Project.id).limit(1)) is not None


def _workflow_names(database) -> list[str]:
    with database.session() as db:
        return sorted(db.scalars(select(Workflow.name)))


@pytest.mark.parametrize("tags", [None, ["shared", "brand-new"]], ids=["name", "name-and-tags"])
def test_a_change_to_a_workflow_deleted_meanwhile(world, monkeypatch, tags):  # noqa: F811
    database, people, ids = world
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, workflows, "_name", Workflow, ids["Notes"])
    _refused(database, lambda db: workflows.update(db, people["mia"], ids["Notes"], name="Notebook",
                                                   description="", tags=tags or ["mia-only", "shared"]))
    assert events_after(database, last) == []
    with database.session() as db:
        assert db.scalar(select(Tag).where(Tag.name == "brand-new")) is None


def test_a_move_of_a_workflow_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, ids = world
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, "get_visible", Workflow, ids["Notes"])
    _refused(database, lambda db: workflows.move(db, people["mia"], ids["Notes"], ids["finance"]))
    assert events_after(database, last) == []


def test_a_move_into_a_project_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, ids = world
    with database.session() as db:
        target = projects.create_team(db, people["owner"], name="Sales", color="#a39fad", description="").id
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, "get_visible", Project, target)
    _refused(database, lambda db: workflows.move(db, people["owner"], ids["Plan"], target))
    with database.session() as db:
        assert db.get(Workflow, ids["Plan"]).project_id == ids["owner"]
    assert events_after(database, last) == []


def test_a_new_workflow_in_a_project_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, _ids = world
    with database.session() as db:
        target = projects.create_team(db, people["owner"], name="Sales", color="#a39fad", description="").id
    last, before = last_event(database), _workflow_names(database)
    delete_meanwhile(monkeypatch, database, workflows, "_name", Project, target)
    _refused(database, lambda db: workflows.create(db, people["owner"], name="Leads", project_id=target))
    assert _workflow_names(database) == before
    assert events_after(database, last) == []


def test_a_copy_of_a_workflow_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, ids = world
    last, before = last_event(database), _workflow_names(database)
    delete_meanwhile(monkeypatch, database, instance_settings, "instance_language", Workflow, ids["Invoices"])
    _refused(database, lambda db: workflows.duplicate(db, people["mia"], ids["Invoices"]))
    assert _workflow_names(database) == [name for name in before if name != "Invoices"]
    assert events_after(database, last) == []


def test_a_delete_of_a_workflow_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, ids = world
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, workflows, "get_visible", Workflow, ids["Notes"])
    _refused(database, lambda db: workflows.delete(db, people["mia"], ids["Notes"]))
    assert events_after(database, last) == []


def _empty_team(database, people) -> int:
    with database.session() as db:
        return projects.create_team(db, people["owner"], name="Sales", color="#a39fad", description="").id


def test_a_change_to_a_project_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, _ids = world
    project_id = _empty_team(database, people)
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, "_team_problems", Project, project_id)
    _refused(database, lambda db: projects.update(db, people["owner"], project_id, name="Sales team", color="#f07a7a",
                                                  description=""))
    assert events_after(database, last) == []


def test_a_delete_of_a_project_deleted_meanwhile(world, monkeypatch):  # noqa: F811
    database, people, _ids = world
    project_id = _empty_team(database, people)
    last = last_event(database)
    delete_meanwhile(monkeypatch, database, projects, "_team_for_owner", Project, project_id)
    _refused(database, lambda db: projects.delete(db, people["owner"], project_id))
    assert events_after(database, last) == []


def test_a_failure_with_the_rows_still_there_is_not_hidden(world, monkeypatch):  # noqa: F811
    """Only a missing row becomes NotFound: a rename to a team name another admin took meanwhile
    (the check bypassed, the unique key refuses it) stays the field problem it is."""
    database, people, _ids = world
    project_id = _empty_team(database, people)
    monkeypatch.setattr(projects, "team_name_taken", lambda *args, **kwargs: False)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.update(db, people["owner"], project_id, name="FINANCE", color="#a39fad", description="")
    assert [(problem.field, problem.message) for problem in error.value.problems] == \
        [("name", "A project with this name exists already.")]
