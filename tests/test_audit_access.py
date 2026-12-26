# SPDX-License-Identifier: AGPL-3.0-or-later
"""The security audit of 5. 12. 2026, part 2 (access control): each finding pinned by a test."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from flowyard import project_members, roles, workflow_members, workflows
from flowyard.credentials import access, service, sharing
from flowyard.models import Credential, ProjectMember, User, WebhookPath
from flowyard.principals import KeyLimit
from flowyard.projects import Invalid
from flowyard.runs import webhook_tests
from tests._world import build, set_role


@pytest.fixture
def world(client):
    return client.app.state.database, client.app.state.secret_box, *build(client.app.state.database)


def _credential(db, box, actor, project_id, name="Pay", **more):
    return service.create(db, actor, box, project_id=project_id, name=name, type="bearer",
                          production={"token": "prod-s3cret"}, production_hosts="api.example.com", **more).id


# --- I1: a workflow's own credentials never follow somebody who may not manage them --------------------------------

def test_a_workflow_with_credentials_one_does_not_manage_is_not_moved(world):
    database, box, people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        made = _credential(db, box, mia, ids["finance"], for_whole_project=False, workflow_id=ids["Invoices"])
        workflow_members.add(db, mia, ids["Invoices"], user_id=people["otto"].id, role="owner")
    with database.session() as db:
        otto = db.get(User, people["otto"].id)
        with pytest.raises(roles.Forbidden) as refused:
            workflows.move(db, otto, ids["Invoices"], ids["otto"])
        assert refused.value.message == workflows.MOVE_KEEPS_CREDENTIALS
        db.rollback()
        credential = db.get(Credential, made)
        assert credential.project_id == ids["finance"] and not access.may_use(db, otto, credential)
    with database.session() as db:  # its maker, an owner of the project, still moves it
        workflows.move(db, db.get(User, people["mia"].id), ids["Invoices"], ids["mia"])
        assert db.get(Credential, made).project_id == ids["mia"]


# --- I2: the maker's own grant counts only while the maker is an editor of the project -----------------------------

def test_a_maker_who_left_the_project_no_longer_reads_uses_or_manages(world):
    database, box, people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        made = _credential(db, box, db.get(User, people["otto"].id), ids["finance"])
    with database.session() as db:
        otto, credential = db.get(User, people["otto"].id), db.get(Credential, made)
        assert access.may_manage(db, otto, credential)  # the maker rotates the token they made
        row = db.scalar(select(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                                    ProjectMember.user_id == otto.id))
        project_members.remove(db, db.get(User, people["mia"].id), ids["finance"], row.id)
    with database.session() as db:
        otto, credential = db.get(User, people["otto"].id), db.get(Credential, made)
        assert [access.may_read(db, otto, credential), access.may_use(db, otto, credential),
                access.may_manage(db, otto, credential)] == [False, False, False]
        assert db.scalar(select(Credential.id).where(Credential.id == made, access.visible_condition(otto))) is None
        assert sharing.members(db, db.get(User, people["mia"].id), made) == []  # the list shows no grant that is none
        with pytest.raises(Exception):
            service.update(db, otto, box, made, production_hosts="evil.example.net")
        db.rollback()
    with database.session() as db:  # shared again by an owner: a grant like any other
        sharing.share(db, db.get(User, people["mia"].id), made, user_id=people["otto"].id, role="user")
    with database.session() as db:
        otto, credential = db.get(User, people["otto"].id), db.get(Credential, made)
        assert access.may_use(db, otto, credential) and not access.may_manage(db, otto, credential)
        assert len(sharing.members(db, db.get(User, people["mia"].id), made)) == 1


def test_a_viewer_s_own_grant_made_as_an_editor_stops_too(world):
    """Demoted, not removed: still in the project, no longer an editor."""
    database, box, people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        made = _credential(db, box, db.get(User, people["otto"].id), ids["finance"])
    set_role(database, ids["finance"], people["otto"], "viewer")
    with database.session() as db:
        otto, credential = db.get(User, people["otto"].id), db.get(Credential, made)
        assert not access.may_use(db, otto, credential) and not access.may_manage(db, otto, credential)
        assert access.may_read(db, otto, credential)  # a member of the project reads its names


# --- M1: a test never listens on a path another workflow has saved -------------------------------------------------

def _hook(path):
    return {"nodes": [{"id": "hook", "type": "webhookTrigger", "name": "Webhook", "position": [0, 0],
                       "params": {"path": path, "method": "POST"}}], "edges": []}


def test_a_test_does_not_listen_on_another_workflow_s_saved_path(world):
    database, _box, people, ids = world
    with database.session() as db:
        db.add(WebhookPath(workflow_id=ids["Invoices"], environment="production", path="orders", node_id="hook",
                           kind="webhook"))
    with database.session() as db:
        otto = db.get(User, people["otto"].id)  # no role in Finance
        with pytest.raises(Invalid) as refused:
            webhook_tests.listen(db, otto, ids["List"], node_id="hook", definition=_hook("orders"))
        assert refused.value.problems[0].message == webhook_tests.PATH_OF_ANOTHER
        db.rollback()
        mia = db.get(User, people["mia"].id)  # one who may edit the holder listens, as in a copy of it
        assert webhook_tests.listen(db, mia, ids["Notes"], node_id="hook", definition=_hook("orders")).path == "orders"


# --- M2: a key limited to a workflow reads that workflow's credentials only ----------------------------------------

def test_a_key_limited_to_a_workflow_reads_only_its_credentials(world):
    database, box, people, ids = world
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        whole = _credential(db, box, mia, ids["finance"], name="Whole")
        own = _credential(db, box, mia, ids["finance"], name="Own", for_whole_project=False,
                          workflow_id=ids["Invoices"])
    with database.session() as db:
        mia = db.get(User, people["mia"].id)
        mia.key_limit = KeyLimit(projects=frozenset(), workflows=frozenset({ids["Invoices"]}))
        seen = set(db.scalars(select(Credential.id).where(access.visible_condition(mia))))
        assert seen == {own}
        assert access.may_read(db, mia, db.get(Credential, own))
        assert not access.may_read(db, mia, db.get(Credential, whole))
        mia.key_limit = KeyLimit(projects=frozenset({ids["finance"]}), workflows=frozenset({ids["Invoices"]}))
        assert set(db.scalars(select(Credential.id).where(access.visible_condition(mia)))) == {whole, own}


@pytest.mark.database
def test_a_maker_who_left_keeps_nothing_through_a_group_they_shared_with_themselves(world):
    """Security audit of 12. 12.: the maker shared the credential with a group they are in, as an owner, and after
    being taken out of the project still read, used and managed it (and set its hosts). What the maker gave a group
    counts for the others of the group, not for the maker once they are no editor of the project."""
    from flowyard import groups
    from tests._world import add_user

    database, box, people, ids = world
    set_role(database, ids["finance"], people["otto"], "editor")
    with database.session() as db:
        owner = db.get(User, people["owner"].id)
        group = groups.create(db, owner, name="Everybody", description="", may_have_api_keys=False).id
        groups.add_member(db, owner, group, people["otto"].id)
        nina = add_user(db, "Nina", "member").id
        groups.add_member(db, owner, group, nina)
    with database.session() as db:
        made = _credential(db, box, db.get(User, people["otto"].id), ids["finance"])
        sharing.share(db, db.get(User, people["otto"].id), made, group_id=group, role="owner")
    with database.session() as db:
        row = db.scalar(select(ProjectMember).where(ProjectMember.project_id == ids["finance"],
                                                    ProjectMember.user_id == people["otto"].id))
        project_members.remove(db, db.get(User, people["mia"].id), ids["finance"], row.id)
    with database.session() as db:
        otto, nina, credential = db.get(User, people["otto"].id), db.get(User, nina), db.get(Credential, made)
        assert [access.may_read(db, otto, credential), access.may_use(db, otto, credential),
                access.may_manage(db, otto, credential)] == [False, False, False]
        assert db.scalar(select(Credential.id).where(Credential.id == made, access.visible_condition(otto))) is None
        assert access.may_use(db, nina, credential)  # the others of the group keep what they were given
        assert db.scalar(select(Credential.id).where(Credential.id == made, access.visible_condition(nina))) == made
        assert len(sharing.members(db, db.get(User, people["mia"].id), made)) == 1  # the group's grant is listed
