# SPDX-License-Identifier: AGPL-3.0-or-later
"""Projects, workflows, versions and tags in the database: the rules the schema itself
keeps (unique names, foreign keys, the same order on both databases), the folded name keys,
and the personal project every account gets."""
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

import manage
from flowyard import accounts, projects
from flowyard.db import Database
from flowyard.models import (EMPTY_DEFINITION, PERSONAL_COLOR, PROJECT_KINDS, PROJECT_ROLES, AuditEvent, Project,
                             ProjectMember, Tag, User, Workflow, WorkflowTag, WorkflowVersion)
from flowyard.text_keys import fold


@pytest.mark.parametrize(("text", "expected"), [
    ("Účtenky ", "uctenky"),
    ("ČTVRTLETNÍ  report", "ctvrtletni report"),
    ("", ""),
    ("   ", ""),
    (" Žádosti\t o\nvrácení ", "zadosti o vraceni"),
    ("Straße", "strasse"),          # casefold, not just lower()
    ("ﬁle", "file"),                # NFKD takes the ligature apart
    ("Ｍarketing", "marketing"),     # a full-width letter is a letter
    # Outside the Latin script only casefold() changes the text: the marks there are letters' parts.
    ("ПРИВЕТ", "привет"),
    ("Ёлка", "ёлка"),
    ("Δέλτα", "δέλτα"),
    ("ガイド", "ガイド"),
    ("日本語", "日本語"),
])
def test_fold(text, expected):
    assert fold(text) == expected


def test_constants():
    assert PROJECT_KINDS == ("personal", "team")
    assert PERSONAL_COLOR == "#a39fad"  # a project's colour is any #rrggbb (flowyard.project_colors)
    assert PROJECT_ROLES == ("owner", "editor", "runner", "viewer")
    assert EMPTY_DEFINITION == {"engine_version": 1, "nodes": [], "edges": [], "settings": {}}


def _user(session, email="ann@example.com", name="Ann") -> User:
    user = User(email=email, name=name)
    session.add(user)
    session.flush()
    return user


def _team(session, name, owner=None) -> Project:
    project = Project(kind="team", name=name, name_key=fold(name), color="#7db2ff",
                      owner_user_id=owner.id if owner is not None else None)
    session.add(project)
    session.flush()
    return project


def _personal(session, user) -> Project:
    project = Project(kind="personal", owner_user_id=user.id, name="", name_key="", color="#a39fad")
    session.add(project)
    session.flush()
    return project


def _workflow(session, project, name="Orders to chat", user=None) -> Workflow:
    workflow = Workflow(project_id=project.id, name=name, name_key=fold(name),
                        created_by=user.id if user else None, updated_by=user.id if user else None)
    session.add(workflow)
    session.flush()
    return workflow


def _count(database, model) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_setup_creates_personal_project(database):
    with database.session() as session:
        owner = accounts.create_first_admin(session, email="owner@example.com", name="Olivia",
                                            password="owner-password-1", language=None)
    with database.session() as session:
        (project,) = session.scalars(select(Project))
        event = session.scalar(select(AuditEvent).where(AuditEvent.action == "project.created"))
    assert (project.kind, project.owner_user_id, project.name, project.name_key, project.color,
            project.description) == ("personal", owner.id, "", "", "#a39fad", "")
    assert project.created_at is not None and project.updated_at is not None
    assert (event.target_type, event.target_id, event.details) == \
        ("project", str(project.id), {"kind": "personal", "owner_id": owner.id})


def test_setup_refused_creates_no_project(database):
    with pytest.raises(ValueError):
        with database.session() as session:
            accounts.create_first_admin(session, email="owner@example.com", name="Olivia", password="short",
                                        language=None)
    assert _count(database, Project) == 0


def test_manage_create_owner_creates_personal_project(database_url, tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWYARD_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FLOWYARD_DATABASE_URL", database_url)
    monkeypatch.setenv("FLOWYARD_OWNER_PASSWORD", "owner-password-1")
    assert manage.main(["create-owner", "--email", "owner@example.com", "--name", "Olivia"]) == 0
    database = Database(database_url)
    try:
        with database.session() as session:
            owner = session.scalar(select(User))
            kinds = [(p.kind, p.owner_user_id) for p in session.scalars(select(Project))]
    finally:
        database.dispose()
    assert kinds == [("personal", owner.id)]


def test_ensure_personal_project_is_idempotent(database):
    with database.session() as session:
        user = _user(session)
        first = projects.ensure_personal_project(session, user)
        second = projects.ensure_personal_project(session, user)
    assert first.id == second.id
    assert _count(database, Project) == 1
    with database.session() as session:
        assert session.scalar(select(func.count()).where(AuditEvent.action == "project.created")) == 1


def test_one_personal_project_per_user(database):
    with database.session() as session:
        user = _user(session)
        _personal(session, user)
        _team(session, "Marketing", owner=user)  # founding team projects is another matter
        _team(session, "Billing", owner=user)
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _personal(session, session.scalar(select(User)))


def test_team_name_unique_regardless_of_case(database):
    with database.session() as session:
        _team(session, "Marketing")
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _team(session, "marketing")
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _team(session, "MARKETING ")
    with database.session() as session:  # personal projects have no name of their own
        _personal(session, _user(session, "ann@example.com"))
        _personal(session, _user(session, "bob@example.com"))
        _team(session, "Účtenky")
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _team(session, "uctenky")
    assert _count(database, Project) == 4


def test_a_team_name_may_equal_a_personal_projects_key(database):
    """Only team names are unique; the key of a personal project is empty anyway, but the rule
    is the index's WHERE, not the empty string."""
    with database.session() as session:
        user = _user(session)
        session.add(Project(kind="personal", owner_user_id=user.id, name="", name_key="marketing", color="#a39fad"))
        _team(session, "Marketing")
    assert _count(database, Project) == 2


def test_project_kind_is_checked(database):
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(Project(kind="Team", name="Marketing", name_key="marketing", color="#a39fad"))


def test_tag_names_unique_regardless_of_case(database):
    with database.session() as session:
        session.add(Tag(name="Slack", name_key=fold("Slack")))
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(Tag(name="slack", name_key=fold("slack")))


def test_member_once_per_project(database):
    with database.session() as session:
        user = _user(session)
        project = _team(session, "Marketing", owner=user)
        session.add(ProjectMember(project_id=project.id, user_id=user.id, role="owner"))
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(ProjectMember(project_id=project.id, user_id=user.id, role="editor"))


def test_members_go_with_their_project_and_their_user(database):
    with database.session() as session:
        ann, bob = _user(session, "ann@example.com"), _user(session, "bob@example.com")
        marketing, billing = _team(session, "Marketing", owner=ann), _team(session, "Billing", owner=ann)
        session.add_all([ProjectMember(project_id=marketing.id, user_id=ann.id, role="owner"),
                         ProjectMember(project_id=marketing.id, user_id=bob.id, role="owner"),
                         ProjectMember(project_id=billing.id, user_id=bob.id, role="owner")])
    with database.session() as session:
        session.execute(delete(Project).where(Project.id == marketing.id))
    with database.session() as session:
        assert [(m.project_id, m.user_id) for m in session.scalars(select(ProjectMember))] == [(billing.id, bob.id)]
        session.execute(delete(User).where(User.id == bob.id))
    assert _count(database, ProjectMember) == 0
    with database.session() as session:  # a team project outlives its founder
        assert [(p.name, p.owner_user_id) for p in session.scalars(select(Project))] == [("Billing", ann.id)]
        session.execute(delete(User).where(User.id == ann.id))
    with database.session() as session:
        assert [(p.name, p.owner_user_id) for p in session.scalars(select(Project))] == [("Billing", None)]


def test_deleting_a_user_keeps_their_personal_project_without_an_owner(database):
    """Its workflows are not lost; and SQLite gives the next account the deleted one's id, which
    must not hand that account the project."""
    with database.session() as session:
        ann = _user(session)
        project = _personal(session, ann)
        workflow = _workflow(session, project, user=ann)
    with database.session() as session:
        session.execute(delete(User).where(User.id == ann.id))
    with database.session() as session:
        session.add(User(id=ann.id, email="carl@example.com", name="Carl"))
    with database.session() as session:
        kept = session.get(Project, project.id)
        orphan = session.get(Workflow, workflow.id)
        assert (kept.kind, kept.owner_user_id) == ("personal", None)
        assert (orphan.project_id, orphan.created_by, orphan.updated_by) == (project.id, None, None)
        carls = projects.ensure_personal_project(session, session.get(User, ann.id))  # one of his own
    assert carls.id != project.id
    with database.session() as session:
        assert {p.id: p.owner_user_id for p in session.scalars(select(Project))} == {project.id: None, carls.id: ann.id}


def test_workflow_needs_a_project(database):
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(Workflow(name="Lonely", name_key="lonely"))
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(Workflow(project_id=999, name="Lost", name_key="lost"))
    assert _count(database, Workflow) == 0


def test_project_with_workflows_cannot_be_deleted_by_the_database(database):
    with database.session() as session:
        project = _team(session, "Marketing")
        _workflow(session, project)
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.execute(delete(Project).where(Project.id == project.id))
    with pytest.raises(IntegrityError):  # the ORM's delete as well
        with database.session() as session:
            session.delete(session.get(Project, project.id))
    assert (_count(database, Project), _count(database, Workflow)) == (1, 1)


def _workflow_with_versions_and_tags(session, project, name, tags):
    """A workflow with versions 1 and 2, version 2 in UAT and version 1 in production."""
    workflow = _workflow(session, project, name)
    versions = [WorkflowVersion(workflow_id=workflow.id, number=number, definition=EMPTY_DEFINITION)
                for number in (1, 2)]
    session.add_all(versions)
    session.flush()
    workflow.uat_version_id, workflow.production_version_id = versions[1].id, versions[0].id
    workflow.tags = tags
    session.flush()
    return workflow


@pytest.mark.parametrize("how", ["orm", "statement"])
def test_deleting_a_workflow_deletes_its_versions_and_tag_links(database, how):
    with database.session() as session:
        project = _team(session, "Marketing")
        slack, orders = Tag(name="slack", name_key="slack"), Tag(name="Orders", name_key="orders")
        session.add_all([slack, orders])
        session.flush()
        gone = _workflow_with_versions_and_tags(session, project, "Gone", [slack, orders])
        kept = _workflow_with_versions_and_tags(session, project, "Kept", [slack])
    with database.session() as session:
        assert [t.name for t in session.get(Workflow, gone.id).tags] == ["Orders", "slack"]  # by key
        if how == "orm":
            session.delete(session.get(Workflow, gone.id))
        else:
            session.execute(delete(Workflow).where(Workflow.id == gone.id))
    with database.session() as session:
        assert [w.id for w in session.scalars(select(Workflow))] == [kept.id]
        assert {v.workflow_id for v in session.scalars(select(WorkflowVersion))} == {kept.id}
        assert [(link.workflow_id, link.tag_id) for link in session.scalars(select(WorkflowTag))] == \
            [(kept.id, slack.id)]
        assert _count(database, Tag) == 2  # tags themselves stay; flowyard.workflows tidies them


def test_a_deployed_version_cannot_be_deleted_alone(database):
    with database.session() as session:
        workflow = _workflow_with_versions_and_tags(session, _team(session, "Marketing"), "Orders", [])
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.execute(delete(WorkflowVersion).where(WorkflowVersion.id == workflow.uat_version_id))
    assert _count(database, WorkflowVersion) == 2


def test_version_numbers_unique_per_workflow(database):
    with database.session() as session:
        project = _team(session, "Marketing")
        first, second = _workflow(session, project, "First"), _workflow(session, project, "Second")
        session.add_all([WorkflowVersion(workflow_id=first.id, number=1, definition=EMPTY_DEFINITION),
                         WorkflowVersion(workflow_id=second.id, number=1, definition=EMPTY_DEFINITION)])
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(WorkflowVersion(workflow_id=first.id, number=1, definition=EMPTY_DEFINITION))


def test_new_workflow_defaults(database):
    with database.session() as session:
        workflow = _workflow(session, _team(session, "Marketing"))
        version = WorkflowVersion(workflow_id=workflow.id, number=1, definition=EMPTY_DEFINITION)
        session.add(version)
    with database.session() as session:
        stored = session.get(Workflow, workflow.id)
        assert (stored.description, stored.uat_version_id, stored.production_version_id, stored.uat_active,
                stored.production_active) == ("", None, None, False, False)
        assert stored.created_at.tzinfo is not None and stored.updated_at is not None
        saved = session.get(WorkflowVersion, version.id)
        assert saved.definition == {"engine_version": 1, "nodes": [], "edges": [], "settings": {}}
        assert saved.saved_by is None and saved.saved_at.tzinfo is not None


# Code-point order: PostgreSQL's usual collations (en_US...) would put "ab" before "a c" and
# "marketing" before "Marketing"; SQLite puts them the other way round.
NAMES = ["marketing", "a-z", "Marketing", "ab", "a c", "az"]
CODE_POINT_ORDER = ["Marketing", "a c", "a-z", "ab", "az", "marketing"]


def test_names_and_keys_sort_the_same_on_both_databases(database):
    with database.session() as session:
        home = _personal(session, _user(session))
        for name in NAMES:  # the keys as they are: this is about the databases' order, not fold()
            session.add(Project(kind="team", name=name, name_key=name, color="#a39fad"))
            session.add(Workflow(project_id=home.id, name=name, name_key=name))
            session.add(Tag(name=name, name_key=name))
    with database.session() as session:
        for model in (Project, Workflow, Tag):
            team_only = (model.kind == "team",) if model is Project else ()
            for column in (model.name, model.name_key):
                assert list(session.scalars(select(column).where(*team_only).order_by(column))) == CODE_POINT_ORDER
