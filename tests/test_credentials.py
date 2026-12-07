# SPDX-License-Identifier: AGPL-3.0-or-later
"""Credentials and their rights (spec 2026-11-29-flowyard-credentials-design.md; plan 21, Task 2): in a
project, read by its members (never their values), used by its editors and those it is shared with as
user, managed by its owners and those it is shared with as owner; an admin manages, but uses only with
a grant."""
from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from flowyard import projects, roles, workflow_versions, workflows
from flowyard.credentials import access, service, store
from flowyard.models import AuditEvent, Group, GroupMember
from flowyard.secret_box import SecretBox
from tests._world import build, set_role

BOX = SecretBox([Fernet.generate_key().decode()])


@pytest.fixture
def world(database):
    people, ids = build(database)
    return database, people, ids


def token(database, people, ids, name="Token", hosts="api.example.com", **more):
    with database.session() as db:
        return service.create(db, people["mia"], BOX, project_id=ids["finance"], name=name, type="bearer",
                              production={"token": "s3cret-prod"}, production_hosts=hosts, **more).id


def test_an_editor_makes_a_credential_whose_values_nobody_reads_back(world):
    database, people, ids = world
    made = token(database, people, ids, uat={"token": "s3cret-uat"}, uat_hosts="uat.example.com")
    with database.session() as db:
        shown = service.view(db, BOX, people["mia"], service.get_visible(db, people["mia"], made))
        events = db.scalars(select(AuditEvent).where(AuditEvent.action == "credential.created")).all()
    assert shown["set"] == {"production": ["token"], "uat": ["token"]}
    assert shown["production_hosts"] == ["api.example.com"] and shown["uat_hosts"] == ["uat.example.com"]
    assert "s3cret" not in json.dumps(shown) and len(events) == 1 and "s3cret" not in json.dumps(events[0].details)


def test_who_reads_uses_and_manages(world):
    database, people, ids = world
    made = token(database, people, ids)

    def rights(who):
        with database.session() as db:
            try:
                found = service.get_visible(db, people[who], made)
            except projects.NotFound:
                return None
            return (access.may_use(db, people[who], found), access.may_manage(db, people[who], found))

    assert rights("otto") is None
    for role, expected in (("viewer", (False, False)), ("runner", (False, False)), ("editor", (True, False)),
                           ("owner", (True, True))):
        set_role(database, ids["finance"], people["otto"], role)
        assert rights("otto") == expected, role
    assert rights("admin") == (False, True)  # an admin manages, but uses another's credential only with a grant
    with database.session() as db:
        service.share(db, people["admin"], made, user_id=people["admin"].id, role="user")
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "credential.shared")) is not None
    assert rights("admin") == (True, True)


def test_shared_to_use_without_seeing_or_to_manage(world):
    database, people, ids = world
    made = token(database, people, ids)
    with database.session() as db:
        service.share(db, people["mia"], made, user_id=people["otto"].id, role="user")
    with database.session() as db:
        found = service.get_visible(db, people["otto"], made)
        listed = [one.id for one in service.list_visible(db, people["otto"])]
        assert (access.may_use(db, people["otto"], found), access.may_manage(db, people["otto"], found)) == (True, False)
        assert listed == [made] and service.view(db, BOX, people["otto"], found)["set"] == {"production": ["token"], "uat": []}
        group = Group(name="Ops", name_key="ops", description="")
        db.add(group)
        db.flush()
        db.add(GroupMember(group_id=group.id, user_id=people["otto"].id))
        db.flush()
        service.unshare(db, people["mia"], made, next(row.id for row in service.members(db, people["mia"], made) if row.user_id == people["otto"].id))
        service.share(db, people["mia"], made, group_id=group.id, role="owner")
    with database.session() as db:
        assert access.may_manage(db, people["otto"], service.get_visible(db, people["otto"], made))


def test_a_credential_sent_to_hosts_needs_them_where_it_has_values(world):
    """The owner, 30. 11.: the hosts did not look required, and without them a value goes nowhere. Production always,
    UAT when it has values of its own; an old credential without them says so at its next save."""
    from flowyard.models import Credential

    database, people, ids = world
    fields = {"project_id": ids["finance"], "type": "bearer", "production": {"token": "t"}}
    for name, more, field in (("No hosts", {"production_hosts": ""}, "production_hosts"),
                              ("No UAT hosts", {"production_hosts": "api.example.com", "uat": {"token": "u"},
                                                "uat_hosts": ""}, "uat_hosts")):
        with database.session() as db, pytest.raises(projects.Invalid) as refused:
            service.create(db, people["mia"], BOX, name=name, **fields, **more)
        assert [(problem.field, problem.message) for problem in refused.value.problems] == \
            [(field, "Fill in the hosts it may go to: without them its values go nowhere.")]
    made = token(database, people, ids, uat_uses_production=True)  # no values of its own for UAT: no UAT hosts
    with database.session() as db:
        db.get(Credential, made).production_hosts = ""  # made before the rule
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.update(db, people["mia"], BOX, made, name="Renamed")
    assert [problem.field for problem in refused.value.problems] == ["production_hosts"]


def test_sharing_needs_the_hosts_the_values_may_go_to(world):
    from flowyard.models import Credential

    database, people, ids = world
    made = token(database, people, ids)
    with database.session() as db:
        db.get(Credential, made).production_hosts = ""  # a credential made before hosts were required
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.share(db, people["mia"], made, user_id=people["otto"].id, role="user")
    assert refused.value.problems[0].message == "Sharing needs the hosts its values may go to."
    with database.session() as db:  # a secret goes to no host: shared without
        secret = service.create(db, people["mia"], BOX, project_id=ids["finance"], name="Key", type="secret",
                                production={"secret": "k"}).id
        service.share(db, people["mia"], secret, user_id=people["otto"].id, role="user")


def test_values_stay_unless_they_are_written_again(world):
    database, people, ids = world
    made = token(database, people, ids, uat={"token": "u1"}, uat_hosts="uat.example.com")
    with database.session() as db:
        service.update(db, people["mia"], BOX, made, production={"token": ""})
        found = service.get_visible(db, people["mia"], made)
        assert (store.get(BOX, found, "production"), store.get(BOX, found, "uat")) == ({"token": "s3cret-prod"}, {"token": "u1"})
        service.update(db, people["mia"], BOX, made, production={"token": "s3cret-2"}, clear_uat=True,
                       uat_uses_production=True)
        assert (store.get(BOX, found, "production"), store.get(BOX, found, "uat")) == ({"token": "s3cret-2"}, None)
        assert found.uat_uses_production
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "credential.uat_uses_production"))


@pytest.mark.parametrize(("values", "message"), [
    ({"name": "Token"}, "Another credential of the project has this name."),
    ({"type": "nonsense"}, "This kind of credential is unknown."),
    ({"production": {"token": ""}}, "Fill this in."),
    ({"production_hosts": "http://api.example.com"}, "One host a line: a name such as api.example.com or *.example.com."),
    ({"name": " "}, "A name has 1 to 100 characters."),
])
def test_what_a_credential_needs(world, values, message):
    database, people, ids = world
    token(database, people, ids)
    fields = {"name": "Other", "type": "bearer", "production": {"token": "t"}, "production_hosts": "", **values}
    with database.session() as db, pytest.raises(projects.Invalid) as refused:
        service.create(db, people["mia"], BOX, project_id=ids["finance"], **fields)
    assert message in [problem.message for problem in refused.value.problems]


def test_hosts_are_names_or_patterns_in_lower_case_and_ascii():
    assert access.parse_hosts("API.Example.com\n\n*.example.org \nPříklad.cz") == \
        ["api.example.com", "*.example.org", "xn--pklad-zsa96e.cz"]
    assert access.host_allowed("api.example.com", ["*.example.com"]) and access.host_allowed("example.com", ["example.com"])
    assert not access.host_allowed("example.com", ["*.example.com"]) and not access.host_allowed("evil.com", [])


def test_only_a_manager_deletes_and_the_page_says_how_many_workflows_name_it(world):
    database, people, ids = world
    made = token(database, people, ids)
    content = {"engine_version": 1, "settings": {}, "edges": [], "nodes": [
        {"id": "h", "name": "Call", "type": "httpRequest", "type_version": 1, "position": [0, 0],
         "params": {"url": "https://api.example.com"}, "credentials": {"auth": made}, "settings": {}}]}
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=content)
        assert service.named_by(db, made) == 1
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db, pytest.raises(roles.Forbidden):
        service.delete(db, people["otto"], made)
    with database.session() as db:
        service.delete(db, people["mia"], made)
    with database.session() as db, pytest.raises(projects.NotFound):
        service.get_visible(db, people["mia"], made)
    assert workflows  # the workflow stays; its step fails at run "The credential is not there." (Task 3)


# -- the review of plan 21 -----------------------------------------------------------------------------------
def calling(credential_id, url="https://api.example.com"):
    return {"engine_version": 1, "settings": {}, "edges": [{"from": "m", "output": "main", "to": "h", "input": "main"}],
            "nodes": [{"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0],
                       "params": {}, "credentials": {}, "settings": {}},
                      {"id": "h", "name": "Call", "type": "httpRequest", "type_version": 1, "position": [240, 0],
                       "params": {"url": url}, "credentials": {"auth": credential_id}, "settings": {}}]}


def test_a_step_names_only_a_credential_its_saver_may_use(world):
    """C1: a co-editor put another person's credential by its id into a step; her Run then used it."""
    database, people, ids = world
    with database.session() as db:
        hers = service.create(db, people["mia"], BOX, project_id=ids["mia"], name="Mine", type="bearer",
                              production={"token": "t"}, production_hosts="api.example.com").id
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db, pytest.raises(workflow_versions.DefinitionRefused) as refused:
        workflow_versions.save(db, people["otto"], ids["Invoices"], target="uat", base_version=1, definition=calling(hers))
    assert [(problem.node_id, problem.field, problem.message) for problem in refused.value.problems] == \
        [("h", "auth", "You may not use this credential.")]
    with database.session() as db:
        saved = workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=1, definition=calling(hers))
    changed = calling(hers, url="https://api.example.com/v2")
    with database.session() as db:  # I4: kept, it is no new choice; but its runs act for him now
        result = workflow_versions.save(db, people["otto"], ids["Invoices"], target="uat", base_version=saved.number,
                                        definition=changed)
    assert [(problem.node_id, problem.field, problem.message) for problem in result.warnings] == \
        [("h", "auth", "Runs of this version act for you, and you may not use this credential: this step will fail.")]


def test_the_count_before_delete_knows_the_versions_that_run(world):
    """I2: production named it, a newer UAT version did not; the dialog said no workflow names it."""
    database, people, ids = world
    made = token(database, people, ids)
    with database.session() as db:
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="production", base_version=1,
                               definition=calling(made))
        plain = calling(made)
        plain["nodes"][1]["credentials"] = {}
        workflow_versions.save(db, people["mia"], ids["Invoices"], target="uat", base_version=2, definition=plain)
        assert service.named_by(db, made) == 1


def test_who_makes_a_credential_manages_it_and_the_uat_exception_is_audited_at_once(world):
    """I3: an editor made one and could not change its token afterwards; the exception went unaudited."""
    database, people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        made = service.create(db, people["otto"], BOX, project_id=ids["finance"], name="His", type="bearer",
                              production={"token": "t"}, production_hosts="api.example.com", uat_uses_production=True).id
        assert db.scalar(select(AuditEvent.action).where(AuditEvent.action == "credential.uat_uses_production")) is not None
    with database.session() as db:
        service.update(db, people["otto"], BOX, made, production={"token": "t2"})
        assert [row.role for row in service.members(db, people["otto"], made)] == ["owner"]
