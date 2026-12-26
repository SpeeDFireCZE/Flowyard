# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 60, Task 5 (the owner, 7. 12.): each installed version lists the workflows that use it and where; the unused
older versions of a step go at once (never the newest, never one in use); installing a newer version switches no
workflow: the editor offers the update (frontend/src/customUpdates.js)."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import select

from flowyard import workflow_versions
from flowyard.custom_steps import registry, store
from flowyard.models import CustomStep, Workflow
from tests._engine import definition, edge, node
from tests._world import build, sign_in
from tests.conftest import form_token
from tests.test_custom_step_format import CLOUDFLARE


def _version(number):
    data = copy.deepcopy(CLOUDFLARE)
    data["version"] = number
    return data


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    with client.app.state.database.session() as db:
        for number in ("1.0.0", "1.1.0", "1.2.0"):
            store.install(db, people["owner"], _version(number), None)
        db.commit()
        registry.refresh(db)
    yield people, ids
    with client.app.state.database.session() as db:
        db.query(CustomStep).delete()
        db.commit()
        registry.refresh(db)


def _uses(db, people, ids, name, number, *, production=False):
    version, _workflow = workflow_versions.latest(db, people["owner"], ids[name])
    saved = workflow_versions.save(db, people["owner"], ids[name], target="uat", base_version=version.number,
                                   definition=definition([node("m", "manualTrigger", "Start"),
                                                          node("c", f"custom:community.cloudflare@{number}", "Cf")],
                                                         [edge("m", "c")]))
    if production:
        workflow = db.get(Workflow, ids[name])
        workflow.production_version_id = workflow.uat_version_id
    db.commit()
    return saved


def test_each_version_lists_the_workflows_that_use_it_and_where(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        _uses(db, people, ids, "Plan", "1.1.0", production=True)
        used = store.users(db)["custom:community.cloudflare@1.1.0"]
        assert [(one["id"], one["name"]) for one in used] == [(ids["Plan"], "Plan")]
        assert {"uat", "production", "newest"} <= set(used[0]["where"])
        assert "custom:community.cloudflare@1.0.0" not in store.users(db)
    sign_in(client, people["owner"])
    page = client.get("/custom-steps").text
    assert f'href="/workflows/{ids["Plan"]}"' in page


def test_delete_unused_keeps_the_newest_and_every_version_in_use(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        _uses(db, people, ids, "Plan", "1.1.0", production=True)
    sign_in(client, people["owner"])
    done = client.post("/custom-steps/by-id/community.cloudflare/delete-unused",
                       data={"csrf_token": form_token(client, "/custom-steps")})
    assert done.status_code == 303
    with client.app.state.database.session() as db:
        assert sorted(row.version for row in db.scalars(select(CustomStep))) == ["1.1.0", "1.2.0"]


def test_installing_a_newer_version_changes_no_workflow(client, world):
    people, ids = world
    with client.app.state.database.session() as db:
        _uses(db, people, ids, "Plan", "1.1.0", production=True)
        workflow = db.get(Workflow, ids["Plan"])
        before = (workflow.uat_version_id, workflow.production_version_id)
        store.install(db, people["owner"], _version("1.3.0"), None)
        db.commit()
        db.refresh(workflow)
        assert (workflow.uat_version_id, workflow.production_version_id) == before
        version, _found = workflow_versions.latest(db, people["owner"], ids["Plan"])
        assert [one["type"] for one in version.definition["nodes"]][1] == "custom:community.cloudflare@1.1.0"


def test_only_one_who_may_install_deletes_unused(client, world):
    people, _ids = world
    sign_in(client, people["mia"])
    refused = client.post("/custom-steps/by-id/community.cloudflare/delete-unused",
                          data={"csrf_token": form_token(client, "/account")})
    assert refused.status_code == 403


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

def test_the_section_asks_as_many_questions_for_ten_versions_as_for_one(client, world):
    """One for each version and workflow: 479 of them for 10 and 44."""
    from sqlalchemy import event

    people, ids = world
    sign_in(client, people["owner"])
    database = client.app.state.database

    def asked():
        statements = []
        hook = lambda *given: statements.append(given[2])  # noqa: E731
        event.listen(database.engine, "before_cursor_execute", hook)
        try:
            assert client.get("/custom-steps").status_code == 200
        finally:
            event.remove(database.engine, "before_cursor_execute", hook)
        return len(statements)

    before = asked()
    with database.session() as db:
        for number in range(3, 10):
            store.install(db, people["owner"], _version(f"1.{number}.0"), None)
        registry.refresh(db)
        _uses(db, people, ids, "Plan", "1.1.0")
        _uses(db, people, ids, "Notes", "1.4.0")
    assert asked() <= before


def test_two_admins_install_one_file_at_once(client, world, monkeypatch):
    """Both looked for it, both found none, and the second was told "server error"."""
    from sqlalchemy.exc import IntegrityError

    from flowyard.projects import Invalid

    people, _ids = world
    with client.app.state.database.session() as db:
        real = store.same_there
        looks = []

        def missed(session, data):
            looks.append(1)
            return None if len(looks) == 1 else real(session, data)  # the first look came before the other's install

        monkeypatch.setattr(store, "same_there", missed)
        before = db.query(CustomStep).count()
        assert store.install(db, people["owner"], _version("1.1.0"), None).version == "1.1.0" and len(looks) == 2
        looks.clear()
        with pytest.raises(Invalid):  # the other's holds something else
            store.install(db, people["owner"], {**_version("1.1.0"), "description": "Mine"}, None)
        assert db.query(CustomStep).count() == before and IntegrityError  # the session goes on


def test_another_server_s_steps_come_and_go_here_too(client, world):
    """With two servers on one database a step ran only on the one it was installed on: "This step is unknown."."""
    from flowyard import nodes

    people, _ids = world
    database = client.app.state.database
    name = "custom:community.cloudflare@2.0.0"
    with database.session() as db:
        store.install(db, people["owner"], _version("2.0.0"), None)  # what the other server did: nothing refreshed here
        db.commit()
        assert name not in nodes.REGISTRY
        registry.follow(db)
        assert name in nodes.REGISTRY
        same = nodes.REGISTRY[name]
        registry.follow(db)
        assert nodes.REGISTRY[name] is same  # nothing changed, nothing is made anew
        row = db.scalar(select(CustomStep).where(CustomStep.version == "2.0.0"))
        store.delete(db, people["owner"], row.id, None)
        db.commit()
        registry.follow(db)
        assert name not in nodes.REGISTRY and "manualTrigger" in nodes.REGISTRY


def test_the_beat_of_the_runs_follows_the_steps(client, world, monkeypatch):
    from flowyard.runs import workers

    seen = []
    monkeypatch.setattr(workers.registry, "follow", lambda _db: seen.append(1))
    monkeypatch.setattr(workers, "FOLLOW_EVERY", 0.0)
    running = workers.Workers(client.app.state.database, client.app.state.settings, None, count=1, poll=0.02)
    try:
        running.start()
        for _wait in range(250):
            if seen:
                break
            running.stopped.wait(0.02)
    finally:
        running.stop()
    assert seen


def test_numbers_no_step_has_are_none(client, world):
    people, _ids = world
    sign_in(client, people["owner"])
    for number in (0, 2**31, 10**30):
        assert client.get(f"/custom-steps/{number}/export").status_code == 404, number
