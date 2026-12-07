# SPDX-License-Identifier: AGPL-3.0-or-later
"""Roles in projects (flowyard.roles, design of users and API keys R4, R5 and R12): viewer <
runner < editor < owner, the highest of the direct membership and the memberships of the user's
groups; an admin of the instance is an owner everywhere, a personal project is its
owner's alone, and a service key reads team projects only, as a viewer. What somebody may not see
is NotFound; what they see but their role does not allow is Forbidden, and nothing changes."""
import secrets

import pytest
from sqlalchemy import delete, select
from sqlalchemy import event as sqlalchemy_event

from flowyard import projects, roles, workflows
from flowyard.models import PROJECT_ROLES, Group, GroupMember, Project, ProjectMember, User, Workflow
from flowyard.principals import ServiceKeyViewer
from flowyard.text_keys import fold
from tests._world import events_after, last_event


def _user(db, name, role="member"):
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


def _group(db, name, users=()) -> Group:
    group = Group(name=name, name_key=fold(name))
    db.add(group)
    db.flush()
    db.add_all([GroupMember(group_id=group.id, user_id=user.id) for user in users])
    return group


def _member(db, project_id, role, *, user=None, group=None) -> None:
    db.add(ProjectMember(project_id=project_id, user_id=user.id if user else None,
                         group_id=group.id if group else None, role=role))
    db.flush()


@pytest.fixture
def world(database):
    """Olivia owns the instance and Adam is an admin. Finance (founded by Olivia) has Vera as a
    viewer, Rita as a runner, Eda as an editor and Paul as an owner; Gina is an editor through the
    group Accounting; Otto is in no project. Legal (founded by Adam) has nobody else yet. Each
    has a workflow, and so has Otto's personal project."""
    with database.session() as db:
        people = {key: _user(db, name, role) for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"), ("vera", "Vera", "member"),
            ("rita", "Rita", "member"), ("eda", "Eda", "member"), ("paul", "Paul", "member"),
            ("gina", "Gina", "member"), ("otto", "Otto", "member"))}
    ids = {}
    with database.session() as db:
        finance = projects.create_team(db, people["owner"], name="Finance", color="#7db2ff", description="")
        legal = projects.create_team(db, people["admin"], name="Legal", color="#f07a7a", description="")
        ids["finance"], ids["legal"] = finance.id, legal.id
        for key, role in (("vera", "viewer"), ("rita", "runner"), ("eda", "editor"), ("paul", "owner")):
            _member(db, finance.id, role, user=people[key])
        accounting = _group(db, "Accounting", [people["gina"]])
        ids["accounting"] = accounting.id
        _member(db, finance.id, "editor", group=accounting)
        ids["otto"] = projects.ensure_personal_project(db, people["otto"]).id
    for name, actor, project in (("Invoices", "owner", "finance"), ("Contracts", "admin", "legal"),
                                 ("List", "otto", "otto")):
        with database.session() as db:
            workflow = workflows.create(db, people[actor], name=name, project_id=ids[project])
            workflows.update(db, people[actor], workflow.id, name=name, description="", tags=[name.lower()])
            ids[name] = workflow.id
    return people, ids


def _role(database, viewer, project_id):
    with database.session() as db:
        return roles.effective_role(db, viewer, db.get(Project, project_id))


def _stored(database):
    """Every project and workflow as stored (to see that a refusal changed nothing)."""
    with database.session() as db:
        found = [(p.id, p.name, p.color, p.description) for p in db.scalars(select(Project).order_by(Project.id))]
        found += [(w.id, w.name, w.project_id, w.description, sorted(t.name for t in w.tags))
                  for w in db.scalars(select(Workflow).order_by(Workflow.id))]
    return found


def _key(*scopes):
    return ServiceKeyViewer(key_id=7, name="Backups", scopes=frozenset(scopes))


# --- the roles ----------------------------------------------------------------------------------

def test_the_roles_from_the_lowest_to_the_highest():
    assert roles.ROLES == ("viewer", "runner", "editor", "owner")
    assert set(roles.ROLES) == set(PROJECT_ROLES)
    found = {(role, minimum) for role in roles.ROLES for minimum in roles.ROLES if roles.at_least(role, minimum)}
    assert found == {(role, minimum) for index, role in enumerate(roles.ROLES) for minimum in roles.ROLES[:index + 1]}
    assert not roles.at_least(None, "viewer")
    assert not roles.at_least("boss", "viewer")  # a role no code gives is no role
    with pytest.raises(ValueError):
        roles.at_least("owner", "boss")


def test_forbidden_is_a_permission_error_and_not_not_found():
    assert issubclass(roles.Forbidden, PermissionError)
    assert not issubclass(roles.Forbidden, projects.NotFound)


@pytest.mark.parametrize(("direct", "through_groups", "expected"), [
    ("viewer", ["editor"], "editor"),
    ("owner", ["viewer"], "owner"),
    (None, ["runner"], "runner"),
    (None, ["viewer", "editor", "runner"], "editor"),
    ("editor", [], "editor"),
    (None, [], None),
])
def test_the_highest_of_the_direct_role_and_the_group_roles_wins(database, world, direct, through_groups, expected):
    people, ids = world
    with database.session() as db:
        nina = _user(db, "Nina")
        if direct:
            _member(db, ids["legal"], direct, user=nina)
        for index, role in enumerate(through_groups):
            _member(db, ids["legal"], role, group=_group(db, f"Group {index}", [nina]))
        # A group she is not in, with a higher role, gives her nothing.
        _member(db, ids["legal"], "owner", group=_group(db, "Others", [people["otto"]]))
    assert _role(database, nina, ids["legal"]) == expected


@pytest.mark.parametrize("key", ["owner", "admin"])
def test_owners_and_admins_of_the_instance_are_owners_of_every_project(database, world, key):
    people, ids = world
    for project in ("finance", "legal", "otto"):
        assert _role(database, people[key], ids[project]) == "owner", project


def test_a_personal_project_is_its_owners_alone(database, world):
    """A member row that somehow got into a personal project gives nothing: not a role, not the
    project in a list."""
    people, ids = world
    with database.session() as db:
        _member(db, ids["otto"], "editor", user=people["vera"])
    assert _role(database, people["otto"], ids["otto"]) == "owner"
    assert _role(database, people["vera"], ids["otto"]) is None
    with database.session() as db:
        assert ids["otto"] not in [project.id for project in projects.visible_projects(db, people["vera"])]
        with pytest.raises(projects.NotFound):
            projects.get_visible(db, people["vera"], ids["otto"])


def test_a_role_that_no_code_gives_is_no_role(database, world):
    """Visibility and the role agree: a member row with an unknown role shows nothing."""
    people, ids = world
    with database.session() as db:
        _member(db, ids["legal"], "boss", user=people["otto"])
    assert _role(database, people["otto"], ids["legal"]) is None
    with database.session() as db, pytest.raises(projects.NotFound):
        projects.get_visible(db, people["otto"], ids["legal"])


# --- service keys (R12) -------------------------------------------------------------------------

@pytest.mark.parametrize(("scopes", "team_role"), [
    (("*",), "viewer"), (("workflows:read",), "viewer"), (("projects:read",), "viewer"),
    (("insights:read",), "viewer"),  # for the numbers of insights only: every route asks for its own scope
    (("executions:read", "users:read"), None), ((), None),
])
def test_a_service_key_reads_team_projects_as_a_viewer(database, world, scopes, team_role):
    _people, ids = world
    key = _key(*scopes)
    assert _role(database, key, ids["finance"]) == team_role
    assert _role(database, key, ids["otto"]) is None  # never a personal project, not even with "*"


def test_a_service_key_does_not_find_personal_projects(database, world):
    _people, ids = world
    key = _key("*")
    with database.session() as db:
        assert [projects.label(p, key) for p in projects.visible_projects(db, key, include_others_personal=True)] == \
            ["Finance", "Legal"]
        assert projects.counts(db, key) == {ids["finance"]: 1, ids["legal"]: 1}
        assert projects.get_visible(db, key, ids["finance"]).id == ids["finance"]
        listed = workflows.list_visible(db, key, workflows.Filters(sort="name"))
        assert [workflow.name for workflow in listed.items] == ["Contracts", "Invoices"]
        assert workflows.visible_tags(db, key) == ["contracts", "invoices"]
        for call in (lambda: projects.get_visible(db, key, ids["otto"]),
                     lambda: workflows.get_visible(db, key, ids["List"]),
                     lambda: workflows.list_visible(db, key, workflows.Filters(project_id=ids["otto"])),
                     lambda: workflows.visible_tags(db, key, project_id=ids["otto"]),
                     lambda: roles.require(db, key, db.get(Project, ids["otto"]), "viewer")):
            with pytest.raises(projects.NotFound):
                call()
        with pytest.raises(roles.Forbidden):  # keys only read
            roles.require(db, key, db.get(Project, ids["finance"]), "runner")


def test_a_service_key_without_a_reading_scope_sees_nothing(database, world):
    _people, ids = world
    key = _key("executions:read")
    with database.session() as db:
        assert projects.visible_projects(db, key, include_others_personal=True) == []
        assert workflows.list_visible(db, key, workflows.Filters()).items == []
        with pytest.raises(projects.NotFound):
            projects.get_visible(db, key, ids["finance"])


# --- require ------------------------------------------------------------------------------------

def test_require_gives_the_role_or_refuses(database, world):
    people, ids = world
    with database.session() as db:
        finance = db.get(Project, ids["finance"])
        assert roles.require(db, people["vera"], finance, "viewer") == "viewer"
        assert roles.require(db, people["gina"], finance, "editor") == "editor"
        assert roles.require(db, people["admin"], finance, "owner") == "owner"
        with pytest.raises(roles.Forbidden):
            roles.require(db, people["vera"], finance, "runner")
        with pytest.raises(roles.Forbidden):
            roles.require(db, people["eda"], finance, "owner")
        with pytest.raises(projects.NotFound):
            roles.require(db, people["otto"], finance, "viewer")


# --- what each role may (R4) --------------------------------------------------------------------

def _workflow_changes(db, actor, ids):
    """Every change of a workflow in Finance (and the moves out of it and into it)."""
    return {
        "create": lambda: workflows.create(db, actor, name="New", project_id=ids["finance"]),
        "update": lambda: workflows.update(db, actor, ids["Invoices"], name="Bills", description="", tags=[]),
        "duplicate": lambda: workflows.duplicate(db, actor, ids["Invoices"]),
        "move": lambda: workflows.move(db, actor, ids["Invoices"], projects.ensure_personal_project(db, actor).id),
        "delete": lambda: workflows.delete(db, actor, ids["Invoices"]),
    }


def _project_changes(db, actor, ids):
    return {
        "update project": lambda: projects.update(db, actor, ids["finance"], name="Money", color="#f07a7a",
                                                  description=""),
        "delete project": lambda: projects.delete(db, actor, ids["finance"]),
    }


@pytest.mark.parametrize("key", ["vera", "rita"])
def test_a_viewer_and_a_runner_see_the_project_but_change_nothing(database, world, key):
    people, ids = world
    actor = people[key]
    with database.session() as db:
        assert projects.get_visible(db, actor, ids["finance"]).name == "Finance"
        assert [p.name for p in projects.visible_projects(db, actor) if p.kind == "team"] == ["Finance"]
        assert workflows.get_visible(db, actor, ids["Invoices"]).name == "Invoices"
        assert [w.name for w in workflows.list_visible(db, actor, workflows.Filters()).items] == ["Invoices"]
    before, last = _stored(database), last_event(database)
    with database.session() as db:
        for name, change in {**_workflow_changes(db, actor, ids), **_project_changes(db, actor, ids)}.items():
            with pytest.raises(roles.Forbidden):
                change()
                pytest.fail(name)
    assert _stored(database) == before
    assert events_after(database, last) == []


@pytest.mark.parametrize("key", ["eda", "gina"])
def test_an_editor_changes_the_workflows_but_not_the_project(database, world, key):
    """Gina is an editor through her group: the same rights. An editor makes, changes and copies
    workflows; moving and deleting them are an owner's (W2), like the project's own settings."""
    people, ids = world
    actor = people[key]
    with database.session() as db:
        changes = _workflow_changes(db, actor, ids)
        for name in ("create", "update", "duplicate"):
            changes[name]()
    with database.session() as db:
        names = sorted(db.scalars(select(Workflow.name).where(Workflow.project_id == ids["finance"],
                                                              Workflow.deleted_at.is_(None))))
    assert names == ["Bills", "Bills (copy)", "New"]
    before, last = _stored(database), last_event(database)
    with database.session() as db:
        changes = _workflow_changes(db, actor, ids)
        for name, change in [*_project_changes(db, actor, ids).items(),
                             ("move", changes["move"]), ("delete", changes["delete"])]:
            with pytest.raises(roles.Forbidden):
                change()
                pytest.fail(name)
    assert _stored(database) == before
    assert events_after(database, last) == []


def test_an_owner_of_the_project_changes_and_deletes_it_without_being_an_admin(database, world):
    people, ids = world
    paul = people["paul"]
    last = last_event(database)
    with database.session() as db:
        projects.update(db, paul, ids["finance"], name="Money", color="#f07a7a", description="")
        workflows.delete(db, paul, ids["Invoices"])
        projects.delete(db, paul, ids["finance"])
    assert [(action, actor) for action, actor, *_rest in events_after(database, last)] == \
        [("project.renamed", paul.id), ("project.updated", paul.id), ("workflow.trashed", paul.id),
         ("project.trashed", paul.id)]
    with database.session() as db:
        assert db.get(Project, ids["finance"]).deleted_at is not None  # in the trash


def test_an_owner_of_the_project_still_cannot_change_a_personal_one(database, world):
    """A personal project stays as it is for its owner too (Invalid, as before)."""
    people, ids = world
    with database.session() as db, pytest.raises(projects.Invalid):
        projects.update(db, people["otto"], ids["otto"], name="Mine", color="#f07a7a", description="")
    with database.session() as db, pytest.raises(projects.Invalid):
        projects.delete(db, people["otto"], ids["otto"])


def test_a_member_creates_a_team_project_and_owns_it(database, world):
    """The owner, 3. 12. (R6 kept this for admins before): any member makes a team project, as its owner."""
    people, _ids = world
    with database.session() as db:
        made = projects.create_team(db, people["paul"], name="Sales", color="#7db2ff", description="")
        assert roles.effective_role(db, people["paul"], made) == "owner"


@pytest.mark.parametrize(("source_role", "target_role", "outcome"), [
    ("owner", "viewer", roles.Forbidden), ("viewer", "editor", roles.Forbidden), ("runner", "owner", roles.Forbidden),
    ("editor", "editor", roles.Forbidden), ("owner", None, projects.NotFound), ("owner", "editor", None),
])
def test_a_move_needs_the_workflow_s_owner_and_an_editor_there(database, world, source_role, target_role, outcome):
    """Nina moves Contracts from Legal into Finance: she owns it (W2) and edits in Finance."""
    people, ids = world
    with database.session() as db:
        nina = _user(db, "Nina")
        _member(db, ids["legal"], source_role, user=nina)
        if target_role:
            _member(db, ids["finance"], target_role, user=nina)
    before, last = _stored(database), last_event(database)
    with database.session() as db:
        if outcome is None:
            assert workflows.move(db, nina, ids["Contracts"], ids["finance"]).project_id == ids["finance"]
            return
        with pytest.raises(outcome):
            workflows.move(db, nina, ids["Contracts"], ids["finance"])
    assert _stored(database) == before
    assert events_after(database, last) == []


def test_a_move_within_its_own_project_still_needs_an_editor(database, world):
    people, ids = world
    with database.session() as db, pytest.raises(roles.Forbidden):
        workflows.move(db, people["vera"], ids["Invoices"], ids["finance"])


# --- groups (Review Focus 4) --------------------------------------------------------------------

def test_a_group_shows_its_projects_to_its_members(database, world):
    people, ids = world
    gina = people["gina"]
    with database.session() as db:
        assert [p.name for p in projects.visible_projects(db, gina) if p.kind == "team"] == ["Finance"]
        assert projects.counts(db, gina)[ids["finance"]] == 1
        assert [w.name for w in workflows.list_visible(db, gina, workflows.Filters()).items] == ["Invoices"]
        assert workflows.visible_tags(db, gina) == ["invoices"]


@pytest.mark.parametrize(("direct", "afterwards"), [(None, projects.NotFound), ("viewer", roles.Forbidden)])
def test_leaving_the_group_takes_its_role_away_at_once(database, world, direct, afterwards):
    """Gina edits Invoices as an editor through Accounting; once she is out of the group, the very
    next change is refused: NotFound when nothing else lets her see Finance, Forbidden when she is
    a viewer of it herself."""
    people, ids = world
    gina = people["gina"]
    if direct:
        with database.session() as db:
            _member(db, ids["finance"], direct, user=gina)
    with database.session() as db:
        workflows.update(db, gina, ids["Invoices"], name="Bills", description="", tags=[])
    with database.session() as db:
        db.execute(delete(GroupMember).where(GroupMember.user_id == gina.id))
    before = _stored(database)
    with database.session() as db, pytest.raises(afterwards):
        workflows.update(db, gina, ids["Invoices"], name="Receipts", description="", tags=[])
    assert _stored(database) == before
    assert _role(database, gina, ids["finance"]) == direct


def test_taking_the_group_out_of_the_project_takes_its_role_away_at_once(database, world):
    people, ids = world
    with database.session() as db:
        db.execute(delete(ProjectMember).where(ProjectMember.group_id == ids["accounting"]))
    with database.session() as db, pytest.raises(projects.NotFound):
        workflows.update(db, people["gina"], ids["Invoices"], name="Receipts", description="", tags=[])


# --- the roles of many projects at once (the lists of the pages) ----------------------------------

def test_the_roles_of_many_projects_are_those_of_each_one(database, world):
    """effective_roles() answers what effective_role() answers for each project, for every kind of
    viewer, with one query for a member's team projects (the overview asks for the projects of its
    rows); a role no code gives is no role there either."""
    people, ids = world
    with database.session() as db:
        _member(db, ids["legal"], "boss", user=people["eda"])
        _member(db, ids["legal"], "viewer", group=db.get(Group, ids["accounting"]))
    viewers = [*people.values(), _key("*"), _key("users:read")]
    with database.session() as db:
        every = list(db.scalars(select(Project).order_by(Project.id)))
        for viewer in viewers:
            expected = {project.id: roles.effective_role(db, viewer, project) for project in every}
            assert roles.effective_roles(db, viewer, every) == expected, getattr(viewer, "name", viewer)
            assert roles.effective_roles(db, viewer, reversed(every)) == expected
        assert roles.effective_roles(db, people["eda"], []) == {}
    with database.session() as db:
        every = list(db.scalars(select(Project)))
        statements = []

        def counted(_connection, _cursor, statement, *_rest):
            statements.append(statement)

        engine = db.get_bind()
        sqlalchemy_event.listen(engine, "before_cursor_execute", counted)
        try:
            found = roles.effective_roles(db, people["gina"], every)
        finally:
            sqlalchemy_event.remove(engine, "before_cursor_execute", counted)
    assert found[ids["finance"]] == "editor" and found[ids["legal"]] == "viewer"
    assert len(statements) == 1
