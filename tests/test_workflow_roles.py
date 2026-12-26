# SPDX-License-Identifier: AGPL-3.0-or-later
"""Roles on one workflow (design of roles and workflow permissions, W2, W3): a grant of a workflow
to a user or a group adds to the role in its project and never takes any away; somebody granted a
workflow alone sees that workflow and nothing else of its project; editors change a workflow,
owners also move and delete it, and a copy needs an editor of the project.

The world is that of tests/_world.py (Olivia and Adam admins; Mia, an owner of Finance; Otto a
member with no role in Finance) with Budget, a second workflow of Finance, and the group Auditors."""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from flowyard import api_keys, key_selection, projects, roles, trash, workflows
from flowyard.models import Group, GroupMember, User, Workflow, WorkflowMember
from flowyard.principals import ServiceKeyViewer
from flowyard.roles import Forbidden
from tests._world import build, set_role


@pytest.fixture
def world(database):
    return build_roles_world(database)


def build_roles_world(database):
    people, ids = build(database)
    with database.session() as db:
        olivia = db.get(User, people["owner"].id)
        ids["Budget"] = workflows.create(db, olivia, name="Budget", project_id=ids["finance"]).id
        workflows.update(db, olivia, ids["Budget"], name="Budget", description="", tags=["budget-only"])
        auditors = Group(name="Auditors", name_key="auditors", description="")
        db.add(auditors)
        db.flush()
        ids["auditors"] = auditors.id
    return people, ids


def grant(database, workflow_id, role, *, user=None, group_id=None) -> None:
    with database.session() as db:
        db.add(WorkflowMember(workflow_id=workflow_id, user_id=user.id if user is not None else None,
                              group_id=group_id, role=role))


def names(db, viewer, **filters) -> list[str]:
    return sorted(workflow.name for workflow in workflows.list_visible(db, viewer, workflows.Filters(**filters)).items)


def role_on(db, viewer, workflow_id) -> str | None:
    return roles.workflow_role(db, viewer, db.get(Workflow, workflow_id))


def test_a_grant_shows_one_workflow_and_nothing_else_of_its_project(database, world):
    people, ids = world
    grant(database, ids["Invoices"], "runner", user=people["otto"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert role_on(db, otto, ids["Invoices"]) == "runner"
        assert names(db, otto) == ["Invoices", "List"]
        assert workflows.get_visible(db, otto, ids["Invoices"]).name == "Invoices"
        for hidden in (lambda: workflows.get_visible(db, otto, ids["Budget"]),
                       lambda: projects.get_visible(db, otto, ids["finance"])):
            with pytest.raises(projects.NotFound):
                hidden()
        assert "money" in workflows.visible_tags(db, otto) and "budget-only" not in workflows.visible_tags(db, otto)
        assert ids["finance"] not in [project.id for project in projects.visible_projects(db, otto)]


def test_a_group_grant_counts_while_one_is_in_the_group(database, world):
    people, ids = world
    with database.session() as db:
        db.add(GroupMember(group_id=ids["auditors"], user_id=people["otto"].id))
    grant(database, ids["Invoices"], "viewer", group_id=ids["auditors"])
    with database.session() as db:
        assert role_on(db, db.get(User, people["otto"].id), ids["Invoices"]) == "viewer"
        db.execute(GroupMember.__table__.delete())
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert role_on(db, otto, ids["Invoices"]) is None and names(db, otto) == ["List"]


def test_the_highest_of_the_project_and_the_workflow(database, world):
    people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    grant(database, ids["Invoices"], "owner", user=people["otto"])
    grant(database, ids["Budget"], "viewer", user=people["otto"])  # never less than the project gives
    with database.session() as db:
        otto, mia, adam = (db.get(User, people[key].id) for key in ("otto", "mia", "admin"))
        assert role_on(db, otto, ids["Invoices"]) == "owner"
        assert role_on(db, otto, ids["Budget"]) == "editor"
        assert role_on(db, mia, ids["Budget"]) == "owner"  # an owner of the project owns its workflows
        assert role_on(db, adam, ids["Budget"]) == "owner"  # an admin of the instance


def test_editors_change_and_copy_owners_also_move_and_delete(database, world):
    people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        workflows.update(db, otto, ids["Budget"], name="Budget 2", description="", tags=[])
        assert workflows.duplicate(db, otto, ids["Budget"]).project_id == ids["finance"]
        for refused in (lambda: workflows.move(db, otto, ids["Budget"], ids["otto"]),
                        lambda: workflows.delete(db, otto, ids["Budget"])):
            with pytest.raises(Forbidden):
                refused()
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        workflows.move(db, mia, ids["Budget"], ids["mia"])
        workflows.delete(db, mia, ids["Invoices"])


def test_somebody_granted_a_workflow_alone_changes_it_but_copies_nothing(database, world):
    people, ids = world
    grant(database, ids["Budget"], "editor", user=people["otto"])
    grant(database, ids["Invoices"], "owner", user=people["otto"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        workflows.update(db, otto, ids["Budget"], name="Budget 2", description="", tags=[])
        with pytest.raises(Forbidden):
            workflows.duplicate(db, otto, ids["Budget"])
        with pytest.raises(Forbidden):
            workflows.delete(db, otto, ids["Budget"])
        workflows.move(db, otto, ids["Invoices"], ids["otto"])  # an owner of it, an editor there
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        workflows.delete(db, otto, ids["Invoices"])


def test_a_personal_key_reads_and_may_choose_a_shared_workflow(database, world):
    people, ids = world
    grant(database, ids["Invoices"], "viewer", user=people["otto"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        otto.api_keys_override = "allow"
        offered = {workflow.id for project in key_selection.selectable(db, otto, "personal")
                   for workflow in project.workflows}
        assert ids["Invoices"] in offered and ids["Budget"] not in offered
        key, _token = api_keys.create_personal(db, otto, name="Shared", scopes=["workflows:read"],
                                               workflow_ids=[ids["Invoices"]])
        otto.key_limit = key_selection.limit_of(db, key)
        assert names(db, otto) == ["Invoices"]


def test_a_service_key_never_reads_a_shared_workflow_of_a_personal_project(database, world):
    people, ids = world
    grant(database, ids["Notes"], "viewer", user=people["otto"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert "Notes" in names(db, otto)
        key = ServiceKeyViewer(frozenset({"*"}))
        assert "Notes" not in names(db, key) and "Invoices" in names(db, key)


def test_grants_stay_with_a_move_and_the_trash_and_go_with_a_purge(database, world):
    people, ids = world
    grant(database, ids["Invoices"], "viewer", user=people["otto"])
    with database.session() as db:
        workflows.move(db, db.get(User, people["mia"].id), ids["Invoices"], ids["mia"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert "Invoices" in names(db, otto)
        workflows.delete(db, db.get(User, people["mia"].id), ids["Invoices"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert "Invoices" not in names(db, otto)
        trash.restore(db, db.get(User, people["admin"].id), "workflow", ids["Invoices"])
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        assert "Invoices" in names(db, otto)
        adam = db.get(User, people["admin"].id)
        workflows.delete(db, adam, ids["Invoices"])
        trash.purge(db, adam, "workflow", ids["Invoices"])
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(WorkflowMember)) == 0


def test_a_workflow_moved_while_it_is_read_gives_no_role_of_its_former_project(database, world):
    """Its number of the new project beside the old project: a server error, three times in thirty thousand acts."""
    people, ids = world
    with database.session() as db:
        workflow = db.get(Workflow, ids["Invoices"])
        assert roles.workflow_role(db, people["mia"], workflow) == "owner"
        with database.session() as elsewhere:
            projects_of_mia = elsewhere.get(Workflow, ids["Notes"]).project_id
            elsewhere.get(Workflow, ids["Invoices"]).project_id = projects_of_mia
        db.refresh(workflow, ["project_id"])
        assert workflow.project_id != workflow.project.id and roles.workflow_role(db, people["mia"], workflow) is None


def test_mine_counts_a_workflow_owned_by_a_grant(database, world):
    people, ids = world
    grant(database, ids["Invoices"], "owner", user=people["otto"])
    grant(database, ids["Budget"], "editor", user=people["otto"])
    with database.session() as db:
        assert names(db, db.get(User, people["otto"].id), mine=True) == ["Invoices", "List"]


def test_a_refusal_names_the_workflow_to_somebody_granted_it_alone(database, world):
    """Review of plan 08, M3: Otto does not see Finance or its owner, so a refusal names the
    workflow and its owner, and a copy says it needs an editor of the project. A member of the
    project keeps the project's sentence."""
    people, ids = world
    grant(database, ids["Invoices"], "viewer", user=people["otto"])
    set_role(database, ids["finance"], people["admin"], "viewer")  # an admin: no refusal at all
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        with pytest.raises(Forbidden) as refused:
            workflows.update(db, otto, ids["Invoices"], name="X", description="", tags=[])
        assert refused.value.message == roles.WORKFLOW_ROLE_TOO_LOW
        with pytest.raises(Forbidden) as refused:
            workflows.duplicate(db, otto, ids["Invoices"])
        assert refused.value.message == roles.COPY_NEEDS_THE_PROJECT
    set_role(database, ids["finance"], people["otto"], "viewer")
    with database.session() as db:
        with pytest.raises(Forbidden) as refused:
            workflows.update(db, db.get(User, people["otto"].id), ids["Invoices"], name="X", description="", tags=[])
        assert refused.value.message == roles.ROLE_TOO_LOW
