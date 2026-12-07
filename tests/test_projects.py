# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who sees which project, and every change to projects (flowyard.projects): the visibility
rules R3 and R5, team projects created only by the instance's owners and admins (R2, R6) and
changed and deleted by the owners of the project (R4 of the users and API keys design; the roles
themselves are in tests/test_roles.py), unique team names regardless of case and diacritics,
deleting only empty team projects (R4), and an audit event for every change but none for a save
that changes nothing."""
import secrets

import pytest
from sqlalchemy import delete, func, select

from flowyard import i18n, project_colors, projects, roles
from flowyard.models import AuditEvent, Project, ProjectMember, User, Workflow
from flowyard.text_keys import fold


def _user(db, name, role="member"):
    user = User(email=f"user-{secrets.token_hex(4)}@example.com", name=name, instance_role=role)
    db.add(user)
    db.flush()
    projects.ensure_personal_project(db, user)
    return user


@pytest.fixture
def people(database):
    """An owner and an admin of the instance, and two members ("Mia" will be in a team project,
    "Otto" in none)."""
    with database.session() as db:
        return {key: _user(db, name, role) for key, name, role in (
            ("owner", "Olivia", "admin"), ("admin", "Adam", "admin"),
            ("mia", "Mia", "member"), ("otto", "Otto", "member"))}


def _personal_id(database, user) -> int:
    with database.session() as db:
        return db.scalar(select(Project.id).where(Project.kind == "personal", Project.owner_user_id == user.id))


def _team(database, founder, name, members=(), role="owner") -> Project:
    """A team project founded by `founder`, with `members` in `role`."""
    with database.session() as db:
        project = projects.create_team(db, founder, name=name, color="#7db2ff", description="")
        db.add_all([ProjectMember(project_id=project.id, user_id=member.id, role=role) for member in members])
    return project


def _workflow(database, project_id, name="Orders"):
    with database.session() as db:
        workflow = Workflow(project_id=project_id, name=name, name_key=fold(name))
        db.add(workflow)
    return workflow


def _last_event(database) -> int:
    with database.session() as db:
        return db.scalar(select(func.max(AuditEvent.id))) or 0


def _events_after(database, last) -> list[tuple]:
    with database.session() as db:
        return [(event.action, event.actor_id, event.target_type, event.target_id, event.details)
                for event in db.scalars(select(AuditEvent).where(AuditEvent.id > last).order_by(AuditEvent.id))]


def _problems(error) -> list[tuple]:
    return [(problem.field, problem.message, dict(problem.values)) for problem in error.value.problems]


def _labels(database, viewer, **options) -> list[str]:
    with database.session() as db:
        return [projects.label(project, viewer) for project in projects.visible_projects(db, viewer, **options)]


# --- who sees what ------------------------------------------------------------------------------

def test_errors_are_lookup_and_value_errors():
    assert issubclass(projects.NotFound, LookupError)
    assert issubclass(projects.Invalid, ValueError)


def test_default_lists_show_own_personal_project_then_teams_by_name(database, people):
    _team(database, people["owner"], "Zálohy", members=[people["mia"]])
    _team(database, people["admin"], "účtenky")
    _team(database, people["owner"], "Archive")
    expected_admin = ["Personal", "Archive", "účtenky", "Zálohy"]
    assert _labels(database, people["owner"]) == expected_admin
    assert _labels(database, people["admin"]) == expected_admin  # sees teams it is not a member of
    assert _labels(database, people["mia"]) == ["Personal", "Zálohy"]
    assert _labels(database, people["otto"]) == ["Personal"]


def test_others_personal_projects_only_for_admins_on_request(database, people):
    with database.session() as db:
        for name in ("Žaneta", "Zbyněk", "adam"):
            _user(db, name)
        gone = _user(db, "Gone")
    with database.session() as db:
        db.execute(delete(User).where(User.id == gone.id))
    _team(database, people["owner"], "Finance")
    # Ordered by the folded name of the owner, then by the name itself ("Adam" before "adam"),
    # so a "Z" with a caron comes before "Zb"; the project of a deleted user last.
    others = ["Personal: Adam", "Personal: adam", "Personal: Mia", "Personal: Otto", "Personal: Žaneta",
              "Personal: Zbyněk", "Personal (deleted user)"]
    assert _labels(database, people["owner"], include_others_personal=True) == ["Personal", "Finance", *others]
    assert _labels(database, people["owner"]) == ["Personal", "Finance"]
    # A member asking for them gets the default list.
    assert _labels(database, people["mia"], include_others_personal=True) == ["Personal"]


@pytest.mark.parametrize(("viewer", "visible"), [
    ("owner", {"owner", "admin", "mia", "otto", "finance", "legal"}),
    ("admin", {"owner", "admin", "mia", "otto", "finance", "legal"}),
    ("mia", {"mia", "finance"}),
    ("otto", {"otto"}),
])
def test_get_visible(database, people, viewer, visible):
    ids = {key: _personal_id(database, user) for key, user in people.items()}
    ids["finance"] = _team(database, people["owner"], "Finance", members=[people["mia"]]).id
    ids["legal"] = _team(database, people["admin"], "Legal").id
    for key, project_id in ids.items():
        with database.session() as db:
            if key in visible:
                assert projects.get_visible(db, people[viewer], project_id).id == project_id
            else:
                with pytest.raises(projects.NotFound):
                    projects.get_visible(db, people[viewer], project_id)
    with database.session() as db, pytest.raises(projects.NotFound):
        projects.get_visible(db, people[viewer], max(ids.values()) + 1)


def test_label(database, people):
    with database.session() as db:
        gone = _user(db, "Gone")
    gone_id = _personal_id(database, gone)
    with database.session() as db:
        db.execute(delete(User).where(User.id == gone.id))
    finance = _team(database, people["owner"], "Finance")
    owner = people["owner"]
    with database.session() as db:
        own = projects.get_visible(db, owner, _personal_id(database, owner))
        mias = projects.get_visible(db, owner, _personal_id(database, people["mia"]))
        orphan = projects.get_visible(db, owner, gone_id)
        team = projects.get_visible(db, owner, finance.id)
    found = [projects.label(project, owner) for project in (own, mias, orphan, team)]
    assert found == ["Personal", "Personal: Mia", "Personal (deleted user)", "Finance"]
    with i18n.language("cs"):
        found = [projects.label(project, owner) for project in (own, mias, orphan, team)]
    assert found == ["Osobní", "Osobní: Mia", "Osobní (smazaný uživatel)", "Finance"]
    # Mia's own project is "Personal" to her.
    assert projects.label(mias, people["mia"]) == "Personal"


def test_counts_of_visible_projects(database, people):
    finance = _team(database, people["owner"], "Finance", members=[people["mia"]])
    empty = _team(database, people["owner"], "Empty")
    mia_id, otto_id = _personal_id(database, people["mia"]), _personal_id(database, people["otto"])
    for project_id, number in ((finance.id, 3), (mia_id, 2), (otto_id, 1)):
        for index in range(number):
            _workflow(database, project_id, f"Workflow {index}")
    with database.session() as db:
        assert projects.counts(db, people["mia"]) == {mia_id: 2, finance.id: 3}
        assert projects.counts(db, people["otto"]) == {otto_id: 1}
        everything = projects.counts(db, people["owner"])
    assert everything[finance.id] == 3 and everything[empty.id] == 0
    assert everything[mia_id] == 2 and everything[otto_id] == 1
    assert everything[_personal_id(database, people["owner"])] == 0


def test_the_workflow_count_of_one_project(database, people):
    """What a project's page and the API need of one project, without counting every other."""
    finance = _team(database, people["owner"], "Finance")
    empty = _team(database, people["owner"], "Empty")
    for index in range(3):
        _workflow(database, finance.id, f"Workflow {index}")
    with database.session() as db:
        assert (projects.workflow_count(db, finance.id), projects.workflow_count(db, empty.id)) == (3, 0)


# --- creating a team project --------------------------------------------------------------------

@pytest.mark.parametrize("founder", ["owner", "admin"])
def test_admins_create_team_projects_and_become_members(database, people, founder):
    actor = people[founder]
    last = _last_event(database)
    with database.session() as db:
        project = projects.create_team(db, actor, name="  Účtenky ", color="#5fd0ae", description="Bills")
    with database.session() as db:
        stored = db.get(Project, project.id)
        members = [(m.user_id, m.role) for m in db.scalars(select(ProjectMember).where(
            ProjectMember.project_id == project.id))]
    assert (stored.kind, stored.name, stored.name_key, stored.color, stored.description, stored.owner_user_id) == \
        ("team", "Účtenky", "uctenky", "#5fd0ae", "Bills", actor.id)
    assert members == [(actor.id, "owner")]
    assert _events_after(database, last) == [
        ("project.created", actor.id, "project", str(project.id), {"kind": "team", "name": "Účtenky"})]


def test_members_create_team_projects_and_own_them(database, people):
    """Plan 28d (the owner, 3. 12.): every member makes team projects, and is their owner."""
    with database.session() as db:
        project = projects.create_team(db, people["mia"], name="Finance", color="#7db2ff", description="")
        assert project.kind == "team"
        members = [(row.user_id, row.role) for row in db.scalars(select(ProjectMember)
                                                                .where(ProjectMember.project_id == project.id))]
        assert members == [(people["mia"].id, "owner")]


@pytest.mark.parametrize("name", ["marketing", "MARKETING ", "Márketing", " marketing  "])
def test_team_names_differing_only_in_case_or_diacritics_are_taken(database, people, name):
    """Review Focus 4."""
    _team(database, people["owner"], "Marketing")
    last = _last_event(database)
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.create_team(db, people["admin"], name=name, color="#7db2ff", description="")
    assert _problems(error) == [("name", "A project with this name exists already.", {})]
    assert _events_after(database, last) == []


def test_a_taken_name_is_reported_with_the_other_problems(database, people):
    _team(database, people["owner"], "Marketing")
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.create_team(db, people["owner"], name="MARKETING", color="pink", description="")
    assert _problems(error) == [("name", "A project with this name exists already.", {}),
                                ("color", "Choose a color.", {})]


def test_a_name_taken_meanwhile_is_a_field_problem_and_the_session_goes_on(database, people, monkeypatch):
    """Two admins founding "Marketing" at once: both pass the check, the database's unique key
    stops the second, which gets the same problem at the field - and its session can still be
    used, for the page that shows the problem."""
    _team(database, people["owner"], "Marketing")
    monkeypatch.setattr(projects, "_team_name_taken", lambda *args, **kwargs: False)
    last = _last_event(database)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as error:
            projects.create_team(db, people["admin"], name="marketing", color="#7db2ff", description="")
        assert projects.label(projects.create_team(db, people["admin"], name="Sales", color="#f07a7a",
                                                   description=""), people["admin"]) == "Sales"
    assert _problems(error) == [("name", "A project with this name exists already.", {})]
    with database.session() as db:
        names = sorted(db.scalars(select(Project.name).where(Project.kind == "team")))
    assert names == ["Marketing", "Sales"]
    assert [event[0] for event in _events_after(database, last)] == ["project.created"]


def test_a_new_project_is_undone_with_the_transaction(database, people):
    """The insert runs in a savepoint (for the problem above); on SQLite that savepoint must not
    commit the project on its own when the rest of the transaction fails."""
    with pytest.raises(RuntimeError), database.session() as db:
        projects.create_team(db, people["owner"], name="Finance", color="#7db2ff", description="")
        raise RuntimeError("the caller fails after the project was created")
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(Project).where(Project.kind == "team")) == 0
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "project.created", AuditEvent.actor_id.is_not(None))) == 0


@pytest.mark.parametrize(("name", "color", "description", "expected"), [
    ("   ", "#7db2ff", "", [("name", "Enter a name.#of a project or workflow", {})]),
    ("x" * 101, "#7db2ff", "", [("name", "The name can have at most {max} characters.#of a project or workflow",
                              {"max": 100})]),
    ("Fin\x00ance", "#7db2ff", "", [("name", "The name contains characters that are not allowed.#of a project or "
                                  "workflow", {})]),
    # Every character folds into 18, so the key would not fit its column.
    ("ﷺ" * 30, "#7db2ff", "", [("name", "The name is too long.", {})]),
    ("Finance", "pink", "", [("color", "Choose a color.", {})]),
    ("Finance", "#7db2ff", "x" * 501, [("description", "The description can have at most {max} characters.",
                                     {"max": 500})]),
    ("Finance", "#7db2ff", "a\x07b", [("description", "The description contains characters that are not allowed.",
                                    {})]),
    ("", "", "x" * 501, [("name", "Enter a name.#of a project or workflow", {}),
                         ("color", "Choose a color.", {}),
                         ("description", "The description can have at most {max} characters.", {"max": 500})]),
])
def test_invalid_team_projects(database, people, name, color, description, expected):
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.create_team(db, people["owner"], name=name, color=color, description=description)
    assert _problems(error) == expected


def test_limits_are_inclusive(database, people):
    with database.session() as db:
        project = projects.create_team(db, people["owner"], name="x" * 100, color="#f07a7a",
                                       description="Line one\nline two\t" + "y" * 480)
    assert len(project.name) == 100 and project.description.startswith("Line one\n")


def test_line_breaks_of_a_description_are_one_character(database, people):
    """A browser counts a line break in a <textarea maxlength> as one character but sends it as
    CRLF: the description stores each as one new line and counts it so, also when it is changed."""
    with database.session() as db:
        project = projects.create_team(db, people["owner"], name="Finance", color="#7db2ff",
                                       description="Line one\r\nline two\rline three\r\n" + "y" * 471)
    assert len(project.description) == 500 and project.description.startswith("Line one\nline two\nline three\n")
    with database.session() as db:
        changed = projects.update(db, people["owner"], project.id, name="Finance", color="#7db2ff",
                                  description="A\r\nB")
    assert changed.description == "A\nB"


# --- the colour -----------------------------------------------------------------------------------

def test_a_colour_is_stored_as_six_lowercase_digits(database, people):
    with database.session() as db:
        project = projects.create_team(db, people["owner"], name="Finance", color="#ABC", description="")
    assert project.color == "#aabbcc"
    last = _last_event(database)
    with database.session() as db:
        same = projects.update(db, people["owner"], project.id, name="Finance", color="#AABBCC", description="")
    assert same.color == "#aabbcc" and _events_after(database, last) == []
    with database.session() as db:
        assert projects.update(db, people["owner"], project.id, name="Finance", color=" #7DB2FF ",
                               description="").color == "#7db2ff"


@pytest.mark.parametrize("color", ["grey", "blue", "#12345", "7db2ff", ""])
def test_a_name_of_a_colour_or_a_wrong_code_is_refused(database, people, color):
    """The six named colours of before migration 0006 are no colours any more."""
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.create_team(db, people["owner"], name="Finance", color=color, description="")
    assert _problems(error) == [("color", "Choose a color.", {})]
    finance = _team(database, people["owner"], "Finance")
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.update(db, people["owner"], finance.id, name="Finance", color=color, description="")
    assert _problems(error) == [("color", "Choose a color.", {})]


def test_without_a_colour_a_new_project_gets_the_one_suggested(database, people):
    _team(database, people["owner"], "Finance")  # #7db2ff
    with database.session() as db:
        offered = projects.suggest_color(db, people["admin"])
        project = projects.create_team(db, people["admin"], name="Sales", color=None, description="")
    assert project.color == offered
    assert project_colors.hue(offered) == pytest.approx(project_colors.next_hue([project_colors.hue("#7db2ff")]),
                                                         abs=1)


def test_the_suggestion_keeps_away_from_the_team_projects_one_sees_only(database, people):
    """Personal projects are grey and the team projects one does not see do not count."""
    with database.session() as db:
        hidden = projects.create_team(db, people["owner"], name="Hidden", color="#ff0000", description="")
        db.delete(db.get(ProjectMember, db.scalar(select(ProjectMember.id).where(
            ProjectMember.project_id == hidden.id))))
    with database.session() as db:
        assert projects.suggest_color(db, people["mia"]) == project_colors.suggest([])
        assert projects.suggest_color(db, people["owner"]) == project_colors.suggest(["#ff0000"])


def test_the_colours_one_sees(database, people):
    finance = _team(database, people["owner"], "Finance", members=[people["mia"]])
    with database.session() as db:
        projects.create_team(db, people["owner"], name="Legal", color="#123456", description="")
        projects.update(db, people["owner"], finance.id, name="Finance", color="#ABCDEF", description="")
    with database.session() as db:
        assert projects.visible_colors(db, people["mia"]) == ["#a39fad", "#abcdef"]
        assert projects.visible_colors(db, people["owner"]) == ["#123456", "#a39fad", "#abcdef"]


# --- changing and deleting ----------------------------------------------------------------------

def test_update_renames_and_changes_with_one_event_each(database, people):
    finance = _team(database, people["owner"], "Finance")
    last = _last_event(database)
    with database.session() as db:
        changed = projects.update(db, people["admin"], finance.id, name="Money", color="#f07a7a", description="Cash")
    assert (changed.name, changed.name_key, changed.color, changed.description) == ("Money", "money", "#f07a7a", "Cash")
    assert changed.updated_at > finance.updated_at
    target = ("project", str(finance.id))
    assert _events_after(database, last) == [
        ("project.renamed", people["admin"].id, *target, {"from": "Finance", "to": "Money"}),
        ("project.updated", people["admin"].id, *target, {"changed": ["color", "description"]})]


def test_update_without_a_change_records_nothing(database, people):
    finance = _team(database, people["owner"], "Finance")
    last = _last_event(database)
    with database.session() as db:
        same = projects.update(db, people["owner"], finance.id, name=" Finance ", color="#7db2ff", description="")
    assert same.updated_at == finance.updated_at
    assert _events_after(database, last) == []


def test_update_may_change_only_the_case_of_its_own_name(database, people):
    finance = _team(database, people["owner"], "finance")
    last = _last_event(database)
    with database.session() as db:
        assert projects.update(db, people["owner"], finance.id, name="Finance", color="#7db2ff",
                               description="").name == "Finance"
    assert [event[4] for event in _events_after(database, last)] == [{"from": "finance", "to": "Finance"}]


def test_update_to_another_projects_name(database, people):
    _team(database, people["owner"], "Finance")
    legal = _team(database, people["owner"], "Legal")
    with database.session() as db, pytest.raises(projects.Invalid) as error:
        projects.update(db, people["owner"], legal.id, name="FINANCE", color="#7db2ff", description="")
    assert _problems(error) == [("name", "A project with this name exists already.", {})]


def test_update_refusals(database, people):
    finance = _team(database, people["owner"], "Finance", members=[people["mia"]], role="editor")
    mia_id = _personal_id(database, people["mia"])
    last = _last_event(database)
    with database.session() as db:
        with pytest.raises(roles.Forbidden):  # an editor sees it, but only an owner of it changes it (R4)
            projects.update(db, people["mia"], finance.id, name="Mine", color="#7db2ff", description="")
        with pytest.raises(projects.NotFound):  # Otto does not even see it
            projects.update(db, people["otto"], finance.id, name="Mine", color="#7db2ff", description="")
        with pytest.raises(projects.NotFound):
            projects.update(db, people["owner"], finance.id + 100, name="Mine", color="#7db2ff", description="")
        with pytest.raises(projects.Invalid) as error:
            projects.update(db, people["owner"], mia_id, name="Mine", color="#7db2ff", description="")
    assert _problems(error) == [(None, "A personal project cannot be changed.", {})]
    with database.session() as db:
        assert db.get(Project, finance.id).name == "Finance"
    assert _events_after(database, last) == []


def test_delete_an_empty_team_project(database, people):
    """It goes to the trash with its members, for a restore (design of the trash, T3)."""
    finance = _team(database, people["owner"], "Finance", members=[people["mia"]])
    last = _last_event(database)
    with database.session() as db:
        projects.delete(db, people["admin"], finance.id)
    with database.session() as db:
        stored = db.get(Project, finance.id)
        assert stored.deleted_at is not None and stored.deleted_by == people["admin"].id
        assert db.scalar(select(func.count()).select_from(ProjectMember)) > 0
    assert _events_after(database, last) == [
        ("project.trashed", people["admin"].id, "project", str(finance.id), {"name": "Finance"})]


def test_delete_refusals(database, people):
    finance = _team(database, people["owner"], "Finance", members=[people["mia"]])
    empty = _team(database, people["owner"], "Empty")
    _workflow(database, finance.id)
    last = _last_event(database)
    with database.session() as db:
        with pytest.raises(projects.Invalid) as not_empty:
            projects.delete(db, people["owner"], finance.id)
        with pytest.raises(projects.Invalid) as personal:
            projects.delete(db, people["owner"], _personal_id(database, people["mia"]))
        with pytest.raises(projects.NotFound):
            projects.delete(db, people["mia"], empty.id)
        with pytest.raises(projects.NotFound):
            projects.delete(db, people["owner"], empty.id + 100)
    assert _problems(not_empty) == [(None, "Move or delete its workflows first.", {})]
    assert _problems(personal) == [(None, "A personal project cannot be deleted.", {})]
    with database.session() as db:
        assert db.scalar(select(func.count()).select_from(Project)) == 6
    assert _events_after(database, last) == []


def test_a_workflow_added_meanwhile_stops_the_delete(database, people, monkeypatch):
    """Another request puts a workflow into the project after the first check: the check after the
    move to the trash finds it, the move is undone (same problem), and the session goes on."""
    finance = _team(database, people["owner"], "Finance")
    _workflow(database, finance.id)
    real, checks = projects._has_workflows, []
    monkeypatch.setattr(projects, "_has_workflows",
                        lambda *args, **kwargs: checks.append(1) or (len(checks) > 1 and real(*args, **kwargs)))
    with database.session() as db:
        with pytest.raises(projects.Invalid) as error:
            projects.delete(db, people["owner"], finance.id)
        projects.create_team(db, people["owner"], name="Legal", color="#7db2ff", description="")
    assert _problems(error) == [(None, "Move or delete its workflows first.", {})]
    with database.session() as db:
        assert sorted(db.scalars(select(Project.name).where(Project.kind == "team", Project.deleted_at.is_(None)))) == \
            ["Finance", "Legal"]
