# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who sees which workflow, the overview's list (search, filters, order, pages) and every change
to workflows and their tags (flowyard.workflows): a workflow is visible exactly when its project
is (R3, R5), names sort and match regardless of case and diacritics on both databases (R7), and
every change records an audit event, a save that changes nothing none."""
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from flowyard import i18n, instance_settings, projects, workflows
from flowyard.models import AuditEvent, Project, ProjectMember, Tag, User, Workflow, WorkflowVersion

EMPTY = {"engine_version": 1, "nodes": [], "edges": [], "settings": {}}


def _user(db, name, role="member"):
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


@pytest.fixture
def people(database):
    with database.session() as db:
        return {key: _user(db, name, role) for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"),
            ("mia", "Mia", "member"), ("otto", "Otto", "member"))}


def _personal_id(database, user) -> int:
    with database.session() as db:
        return db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == user.id))


def _team(database, founder, name, members=()) -> int:
    with database.session() as db:
        project = projects.create_team(db, founder, name=name, color="#7db2ff", description="")
        db.add_all([ProjectMember(project_id=project.id, user_id=member.id, role="owner") for member in members])
    return project.id


def _create(database, actor, name, project_id=None, tags=(), description=""):
    with database.session() as db:
        workflow = workflows.create(db, actor, name=name, project_id=project_id)
        if tags or description:
            workflow = workflows.update(db, actor, workflow.id, name=name, description=description, tags=list(tags))
    return workflow


@pytest.fixture
def world(database, people):
    """Finance is a team project with Mia as a member; every personal project but Adam's has a
    workflow. The ids of the projects and workflows by name."""
    ids = {"finance": _team(database, people["owner"], "Finance", members=[people["mia"]])}
    for key in people:
        ids[key] = _personal_id(database, people[key])
    for name, actor, project, tags in (("Plan", "owner", "owner", ["plan"]),
                                       ("Invoices", "mia", "finance", ["money", "shared"]),
                                       ("Notes", "mia", "mia", ["mia-only", "shared"]),
                                       ("List", "otto", "otto", ["otto-only"])):
        ids[name] = _create(database, people[actor], name, ids[project], tags).id
    return ids


def _page(database, viewer, **filters):
    with database.session() as db:
        return workflows.list_visible(db, viewer, workflows.Filters(**filters))


def _names(database, viewer, **filters) -> list[str]:
    return [workflow.name for workflow in _page(database, viewer, **filters).items]


def _last_event(database) -> int:
    with database.session() as db:
        return db.scalar(select(func.max(AuditEvent.id))) or 0


def _events_after(database, last) -> list[tuple]:
    with database.session() as db:
        return [(event.action, event.actor_id, event.target_type, event.target_id, event.details)
                for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last).order_by(AuditEvent.id))]


def _problems(error) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in error.value.problems]


def _stored(database, workflow_id):
    with database.session() as db:
        workflow = db.get(Workflow, workflow_id)
        return None if workflow is None else (workflow.name, workflow.project_id, workflow.description,
                                              [tag.name for tag in workflow.tags], workflow.updated_at)


def _tag_names(database) -> list[str]:
    with database.session() as db:
        return sorted(db.scalars(select(Tag.name)))


def test_the_errors_are_the_projects_errors():
    assert workflows.NotFound is projects.NotFound and workflows.Invalid is projects.Invalid


# --- who sees what (Review Focus 1) -------------------------------------------------------------

@pytest.mark.parametrize(("viewer", "listed", "tags", "visible"), [
    ("owner", ["Invoices", "Plan"], ["money", "plan", "shared"], {"Plan", "Invoices", "Notes", "List"}),
    ("admin", ["Invoices"], ["money", "shared"], {"Plan", "Invoices", "Notes", "List"}),
    ("mia", ["Invoices", "Notes"], ["mia-only", "money", "shared"], {"Invoices", "Notes"}),
    ("otto", ["List"], ["otto-only"], {"List"}),
])
def test_visibility(database, people, world, viewer, listed, tags, visible):
    """The default list and its tags hold the viewer's personal project and the team projects it
    may see (an admin's: all of them, R5); a direct link opens what the viewer may see at all."""
    assert _names(database, people[viewer], sort="name") == listed
    with database.session() as db:
        assert workflows.visible_tags(db, people[viewer]) == tags
    for name in ("Plan", "Invoices", "Notes", "List"):
        with database.session() as db:
            if name in visible:
                assert workflows.get_visible(db, people[viewer], world[name]).name == name
            else:
                with pytest.raises(workflows.NotFound):
                    workflows.get_visible(db, people[viewer], world[name])


def test_search_and_tag_filter_show_only_visible_workflows(database, people, world):
    otto = people["otto"]
    assert _names(database, otto, q="notes") == []
    assert _names(database, otto, q="mia-only") == []
    assert _names(database, otto, tag="shared") == []
    assert _names(database, people["mia"], tag="SHARED", sort="name") == ["Invoices", "Notes"]
    assert _names(database, people["owner"], tag="shared") == ["Invoices"]  # Notes is Mia's own


def test_a_project_filter_opens_what_a_direct_link_opens(database, people, world):
    assert _names(database, people["admin"], project_id=world["mia"]) == ["Notes"]
    with database.session() as db:
        assert workflows.visible_tags(db, people["admin"], project_id=world["mia"]) == ["mia-only", "shared"]
    for viewer in ("otto", "mia"):
        with pytest.raises(workflows.NotFound):
            _page(database, people[viewer], project_id=world["otto" if viewer == "mia" else "mia"])
        with database.session() as db, pytest.raises(workflows.NotFound):
            workflows.visible_tags(db, people[viewer], project_id=world["finance"] + 100)


def test_changes_to_invisible_workflows_are_not_found(database, people, world):
    before = {name: _stored(database, world[name]) for name in ("Notes", "List")}
    tags = _tag_names(database)
    last = _last_event(database)
    otto = people["otto"]
    with database.session() as db:
        for change in (lambda: workflows.update(db, otto, world["Notes"], name="Mine", description="", tags=[]),
                       lambda: workflows.duplicate(db, otto, world["Notes"]),
                       lambda: workflows.move(db, otto, world["Notes"], world["otto"]),
                       lambda: workflows.delete(db, otto, world["Notes"]),
                       lambda: workflows.update(db, otto, world["List"] + 100, name="X", description="", tags=[])):
            with pytest.raises(workflows.NotFound):
                change()
    assert {name: _stored(database, world[name]) for name in ("Notes", "List")} == before
    assert _tag_names(database) == tags
    assert _events_after(database, last) == []


def test_admins_change_workflows_in_others_personal_projects(database, people, world):
    """R5: for support, an admin may do in a personal project what its owner may."""
    with database.session() as db:
        workflows.update(db, people["admin"], world["Notes"], name="Notes", description="Checked", tags=["shared"])
    assert _stored(database, world["Notes"])[2:4] == ("Checked", ["shared"])


# --- order, search and pages (Review Focus 2) ---------------------------------------------------

NAMES = ["Účtenky", "Úterní report", "Zálohy", "žádosti", "abc"]


@pytest.fixture
def named(database, people):
    owner = people["owner"]
    created = {name: _create(database, owner, name).id for name in NAMES}
    _create(database, owner, "Bills", tags=["Faktury"])
    return created


def test_sort_by_name_ignores_case_and_diacritics(database, people, named):
    names = _names(database, people["owner"], sort="name")
    assert names == ["abc", "Bills", "Účtenky", "Úterní report", "žádosti", "Zálohy"]


def test_search_folds_the_query(database, people, named):
    owner = people["owner"]
    assert _names(database, owner, q="uctenky") == ["Účtenky"]
    assert _names(database, owner, q="ÚČTENKY") == ["Účtenky"]
    assert _names(database, owner, q="  REPORT ") == ["Úterní report"]
    assert _names(database, owner, q="z", sort="name") == ["žádosti", "Zálohy"]
    assert _names(database, owner, q="faktury") == ["Bills"]  # a tag matches too
    assert _names(database, owner, q="fakt", sort="name") == ["Bills"]


def test_search_takes_wildcards_literally(database, people):
    owner = people["owner"]
    for name in ("100% done", "100 done", "a_b", "axb"):
        _create(database, owner, name)
    assert _names(database, owner, q="100%") == ["100% done"]
    assert _names(database, owner, q="a_b") == ["a_b"]


def _set_times(database, times: dict[int, tuple[datetime, datetime]]) -> None:
    with database.session() as db:
        for workflow_id, (created, updated) in times.items():
            db.execute(update(Workflow).where(Workflow.id == workflow_id).values(created_at=created,
                                                                                 updated_at=updated))


def test_sort_by_updated_and_created_with_equal_times(database, people):
    owner = people["owner"]
    first, second, third = (_create(database, owner, name).id for name in ("First", "Second", "Third"))
    noon = datetime(2026, 11, 26, 12, tzinfo=UTC)
    _set_times(database, {first: (noon, noon + timedelta(hours=2)), second: (noon, noon),
                          third: (noon - timedelta(hours=1), noon)})
    assert _names(database, owner) == ["First", "Third", "Second"]  # equal times: the newer id first
    assert _names(database, owner, sort="updated") == ["First", "Third", "Second"]
    assert _names(database, owner, sort="created") == ["Second", "First", "Third"]
    assert _names(database, owner, sort="bogus") == ["First", "Third", "Second"]  # an unknown order: the default


def test_equal_keys_sort_by_name_then_id(database, people):
    owner = people["owner"]
    ids = [_create(database, owner, name).id for name in ("abc", "Abc", "abc")]
    with database.session() as db:
        found = [w.id for w in workflows.list_visible(db, owner, workflows.Filters(sort="name")).items]
    assert found == [ids[1], ids[0], ids[2]]


def test_pages(database, people):
    owner = people["owner"]
    with database.session() as db:
        for index in range(120):
            workflows.create(db, owner, name=f"Workflow {index:03}", project_id=None)
        db.execute(update(Workflow).values(updated_at=datetime(2026, 11, 26, 12, tzinfo=UTC)))
    pages = [_page(database, owner, page=number) for number in (1, 2, 3)]
    assert workflows.PAGE_SIZE == 50
    assert [(page.page, page.pages, page.total, len(page.items)) for page in pages] == \
        [(1, 3, 120, 50), (2, 3, 120, 50), (3, 3, 120, 20)]
    ids = [workflow.id for page in pages for workflow in page.items]
    assert ids == sorted(ids, reverse=True) and len(set(ids)) == 120  # one order, no row twice
    assert _page(database, owner, page=9).page == 3  # past the end: the last page
    assert _page(database, owner, page=0).page == 1


def test_an_empty_list_has_one_page(database, people):
    page = _page(database, people["admin"])
    assert (page.items, page.total, page.page, page.pages) == ([], 0, 1, 1)


# --- creating -----------------------------------------------------------------------------------

def test_create_in_the_personal_project_with_an_empty_version_in_uat(database, people):
    owner = people["owner"]
    last = _last_event(database)
    workflow = _create(database, owner, "  Orders to chat ")
    personal = _personal_id(database, owner)
    assert (workflow.name, workflow.name_key, workflow.project_id, workflow.description) == \
        ("Orders to chat", "orders to chat", personal, "")
    assert (workflow.created_by, workflow.updated_by) == (owner.id, owner.id)
    # What the pages and the API show is loaded with it.
    assert projects.label(workflow.project, owner) == "Personal"
    assert (workflow.uat_version.number, workflow.production_version, workflow.tags) == (1, None, [])
    with database.session() as db:
        versions = [(v.id, v.number, v.definition, v.saved_by) for v in db.scalars(
            select(WorkflowVersion).where(WorkflowVersion.workflow_id == workflow.id))]
    assert versions == [(workflow.uat_version_id, 1, EMPTY, owner.id)]
    assert _events_after(database, last) == [("workflow.created", owner.id, "workflow", str(workflow.id),
                                              {"name": "Orders to chat", "project_id": personal})]


def test_create_in_a_project_the_actor_cannot_see(database, people, world):
    last = _last_event(database)
    for actor, project_id in (("mia", world["otto"]), ("admin", max(world.values()) + 100)):
        with database.session() as db, pytest.raises(workflows.NotFound):
            workflows.create(db, people[actor], name="X", project_id=project_id)
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(Workflow)) == 4
    assert _events_after(database, last) == []


@pytest.mark.parametrize(("name", "expected"), [
    (" ", [("name", "Enter a name.#of a project or workflow", {})]),
    ("x" * 201, [("name", "The name can have at most {max} characters.#of a project or workflow", {"max": 200})]),
    ("a\tb", [("name", "The name contains characters that are not allowed.#of a project or workflow", {})]),
    ("ﷺ" * 45, [("name", "The name is too long.", {})]),
])
def test_invalid_names(database, people, name, expected):
    with database.session() as db, pytest.raises(workflows.Invalid) as error:
        workflows.create(db, people["owner"], name=name, project_id=None)
    assert _problems(error) == expected


# --- details and tags ---------------------------------------------------------------------------

def test_update_with_one_event_per_kind_of_change(database, people):
    owner = people["owner"]
    workflow = _create(database, owner, "Orders")
    last = _last_event(database)
    with database.session() as db:
        changed = workflows.update(db, people["admin"], workflow.id, name="Orders to chat",
                                   description="Line one\nline two",
                                   tags=[" Slack ", "slack", "SLACK", "", "  ", "Účty", "ucty"])
    assert [tag.name for tag in changed.tags] == ["Slack", "Účty"]
    assert (changed.name, changed.name_key, changed.updated_by) == ("Orders to chat", "orders to chat",
                                                                    people["admin"].id)
    assert changed.updated_at > workflow.updated_at
    target = ("workflow", str(workflow.id))
    assert _events_after(database, last) == [
        ("workflow.renamed", people["admin"].id, *target, {"from": "Orders", "to": "Orders to chat"}),
        ("workflow.updated", people["admin"].id, *target,
         {"changed": ["description", "tags"], "tags_added": ["Slack", "Účty"], "tags_removed": []})]


def test_update_without_a_change_records_nothing(database, people):
    owner = people["owner"]
    workflow = _create(database, owner, "Orders", tags=["Slack", "Účty"], description="Text")
    before = _stored(database, workflow.id)
    last = _last_event(database)
    with database.session() as db:
        workflows.update(db, owner, workflow.id, name=" Orders", description="Text", tags=["ÚČTY", " slack"])
    assert _stored(database, workflow.id) == before
    assert _events_after(database, last) == []


def test_tags_are_shared_by_their_folded_name(database, people):
    owner = people["owner"]
    _create(database, owner, "First", tags=["Slack"])
    second = _create(database, owner, "Second", tags=["slack", "Mail"])
    assert [tag.name for tag in second.tags] == ["Mail", "Slack"]
    assert _tag_names(database) == ["Mail", "Slack"]


def test_a_tag_change_alone_marks_the_workflow_updated(database, people):
    owner = people["owner"]
    workflow = _create(database, owner, "Orders", tags=["Slack"])
    last = _last_event(database)
    with database.session() as db:
        changed = workflows.update(db, people["admin"], workflow.id, name="Orders",
                                   description="", tags=[])
    assert changed.updated_at > workflow.updated_at and changed.tags == []
    assert [event[4] for event in _events_after(database, last)] == [
        {"changed": ["tags"], "tags_added": [], "tags_removed": ["Slack"]}]


def test_removed_tags_without_workflows_disappear(database, people):
    owner = people["owner"]
    first = _create(database, owner, "First", tags=["only", "shared"])
    _create(database, owner, "Second", tags=["shared"])
    with database.session() as db:
        workflows.update(db, owner, first.id, name="First", description="", tags=["new"])
    assert _tag_names(database) == ["new", "shared"]


@pytest.mark.parametrize(("tags", "expected"), [
    ([f"tag {index}" for index in range(21)], [("tags", "A workflow can have at most {max} tags.", {"max": 20})]),
    (["x" * 51], [("tags", "A tag can have at most {max} characters.", {"max": 50})]),
    (["a\nb"], [("tags", "A tag contains characters that are not allowed.", {})]),
    (["a,b"], [("tags", "A tag contains characters that are not allowed.", {})]),  # pages split at commas
    (["ﷺ" * 12], [("tags", "A tag is too long.", {})]),  # 12 characters, a key of 216
])
def test_invalid_tags(database, people, tags, expected):
    workflow = _create(database, people["owner"], "Orders")
    with database.session() as db, pytest.raises(workflows.Invalid) as error:
        workflows.update(db, people["owner"], workflow.id, name="Orders", description="", tags=tags)
    assert _problems(error) == expected
    assert _tag_names(database) == []


def test_tag_limits_are_inclusive_and_count_distinct_tags(database, people):
    tags = [f"tag {index}" for index in range(19)] + ["x" * 50, "TAG 0", " Tag 1 "]  # 20 distinct
    workflow = _create(database, people["owner"], "Orders", tags=tags)
    assert len(workflow.tags) == 20 and "x" * 50 in [tag.name for tag in workflow.tags]
    with database.session() as db, pytest.raises(workflows.Invalid):
        workflows.update(db, people["owner"], workflow.id, name="Orders", description="", tags=[*tags, "one more"])


def test_line_breaks_of_a_description_are_one_character(database, people):
    """As a project's: CRLF and CR are stored as one new line each, and counted so."""
    workflow = _create(database, people["owner"], "Orders")
    with database.session() as db:
        changed = workflows.update(db, people["owner"], workflow.id, name="Orders",
                                   description="One\r\ntwo\rthree\r\n" + "y" * 1986, tags=[])
    assert len(changed.description) == 2000 and changed.description.startswith("One\ntwo\nthree\n")


def test_a_description_has_at_most_2000_characters(database, people):
    workflow = _create(database, people["owner"], "Orders")
    with database.session() as db, pytest.raises(workflows.Invalid) as error:
        workflows.update(db, people["owner"], workflow.id, name="Orders", description="x" * 2001, tags=[])
    assert _problems(error) == [("description", "The description can have at most {max} characters.",
                                 {"max": 2000})]
    assert _stored(database, workflow.id)[2] == ""
    with database.session() as db:
        assert len(workflows.update(db, people["owner"], workflow.id, name="Orders", description="x" * 2000,
                                    tags=[]).description) == 2000


def test_all_problems_at_once(database, people):
    workflow = _create(database, people["owner"], "Orders")
    with database.session() as db, pytest.raises(workflows.Invalid) as error:
        workflows.update(db, people["owner"], workflow.id, name="", description="a\x00b", tags=["x" * 51])
    assert [problem[0] for problem in _problems(error)] == ["name", "description", "tags"]


# --- duplicate, move, delete --------------------------------------------------------------------

def _set_uat_definition(database, workflow_id, definition):
    with database.session() as db:
        version_id = db.get(Workflow, workflow_id).uat_version_id
        db.execute(update(WorkflowVersion).where(WorkflowVersion.id == version_id).values(definition=definition))


def test_duplicate_copies_uat_definition_tags_and_project(database, people, world):
    definition = {"engine_version": 1, "nodes": [{"id": "start"}], "edges": [], "settings": {"a": 1}}
    _set_uat_definition(database, world["Invoices"], definition)
    last = _last_event(database)
    with database.session() as db:
        copy = workflows.duplicate(db, people["mia"], world["Invoices"])
    assert (copy.name, copy.project_id, [tag.name for tag in copy.tags]) == \
        ("Invoices (copy)", world["finance"], ["money", "shared"])
    assert (copy.uat_version.number, copy.production_version, copy.created_by) == (1, None, people["mia"].id)
    with database.session() as db:
        assert db.get(WorkflowVersion, copy.uat_version_id).definition == definition
        assert db.scalar(select(func.count()).select_from(WorkflowVersion).where(
            WorkflowVersion.workflow_id == copy.id)) == 1
    assert _events_after(database, last) == [("workflow.duplicated", people["mia"].id, "workflow", str(copy.id),
                                              {"source_id": world["Invoices"], "name": "Invoices (copy)"})]


def test_the_copy_is_named_in_the_instance_language(database, people):
    workflow = _create(database, people["owner"], "Orders")
    with database.session() as db:
        instance_settings.set_default_language(db, "cs", actor=people["owner"], ip=None)
    with database.session() as db, i18n.language("en"):
        assert workflows.duplicate(db, people["owner"], workflow.id).name == "Orders (kopie)"


def test_the_copy_of_a_long_name_fits(database, people):
    workflow = _create(database, people["owner"], "x" * 200)
    with database.session() as db:
        copy = workflows.duplicate(db, people["owner"], workflow.id)
    assert len(copy.name) == 200 and copy.name.endswith("x (copy)")


def test_move(database, people, world):
    mia = people["mia"]
    last = _last_event(database)
    with database.session() as db:
        moved = workflows.move(db, mia, world["Invoices"], world["mia"])
        assert projects.label(moved.project, mia) == "Personal"
        workflows.move(db, mia, world["Invoices"], world["mia"])  # already there: nothing to record
    assert _stored(database, world["Invoices"])[1] == world["mia"]
    assert _events_after(database, last) == [("workflow.moved", mia.id, "workflow", str(world["Invoices"]),
                                              {"from": world["finance"], "to": world["mia"]})]


@pytest.mark.parametrize("target", ["otto", "missing"])
def test_move_into_a_project_the_actor_cannot_see(database, people, world, target):
    """Review Focus 5: not found, nothing moves, nothing is recorded."""
    before = _stored(database, world["Invoices"])
    last = _last_event(database)
    project_id = world["otto"] if target == "otto" else max(world.values()) + 100
    with database.session() as db, pytest.raises(workflows.NotFound):
        workflows.move(db, people["mia"], world["Invoices"], project_id)
    assert _stored(database, world["Invoices"]) == before
    assert _events_after(database, last) == []


def test_delete_moves_to_the_trash_with_versions_and_tags(database, people, world):
    """Design of the trash, T2: kept for a restore; flowyard.trash deletes them for good later
    (tests/test_trash.py)."""
    last = _last_event(database)
    with database.session() as db:
        workflows.delete(db, people["mia"], world["Notes"])
    with database.session() as db:
        stored = db.get(Workflow, world["Notes"])
        assert stored.deleted_at is not None and stored.deleted_by == people["mia"].id
        assert db.scalar(select(func.count()).select_from(WorkflowVersion).where(
            WorkflowVersion.workflow_id == world["Notes"])) > 0
    assert "mia-only" in _tag_names(database)
    assert _events_after(database, last) == [("workflow.trashed", people["mia"].id, "workflow", str(world["Notes"]),
                                              {"name": "Notes", "project_id": world["mia"], "production_version": None})]
