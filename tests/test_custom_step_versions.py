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
        used = store.used_by(db, "custom:community.cloudflare@1.1.0")
        assert [(one["id"], one["name"]) for one in used] == [(ids["Plan"], "Plan")]
        assert {"uat", "production", "newest"} <= set(used[0]["where"])
        assert store.used_by(db, "custom:community.cloudflare@1.0.0") == []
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
