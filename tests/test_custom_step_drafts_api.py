# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 60, Task 2: Custom steps, a section of its own (the owner, 7. 12.), and the drafts' API the maker uses: read,
save on a revision, preview, install, export, delete; an instance's admin only, as custom_steps.rights says."""
from __future__ import annotations

import copy
import json
import re

import pytest
from sqlalchemy import select

from flowyard import nodes
from flowyard.models import CustomStepDraft
from tests._world import API, sign_in
from tests.conftest import form_token
from tests.test_custom_step_drafts import world  # noqa: F401 - the fixture
from tests.test_custom_step_format import CLOUDFLARE

SECTION = "/custom-steps"


def _new(client):
    made = client.post(f"{SECTION}/new", data={"csrf_token": form_token(client, SECTION)})
    assert made.status_code == 303, made.text[:300]
    found = re.fullmatch(r"/custom-steps/drafts/(\d+)", made.headers["location"])
    assert found, made.headers["location"]
    return int(found.group(1))


def _draft(client, draft_id):
    return f"/api/v1/custom-steps/drafts/{draft_id}"


def test_custom_steps_is_a_section_of_the_side_panel(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    assert 'href="/custom-steps"' in client.get("/").text
    page = client.get(SECTION)
    assert page.status_code == 200 and "New step" in page.text and "Import a step" in page.text
    assert "section=custom-steps" not in client.get("/settings").text
    sign_in(client, people["mia"])
    assert 'href="/custom-steps"' not in client.get("/").text


def test_an_admin_makes_a_draft_and_opens_its_page(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    page = client.get(f"/custom-steps/drafts/{draft_id}")
    assert page.status_code == 200 and f'data-draft="{draft_id}"' in page.text and 'id="maker"' in page.text
    assert "My step" in client.get(SECTION).text  # listed among the drafts


def test_edit_makes_a_draft_of_the_next_version(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    with client.app.state.database.session() as db:
        from flowyard.custom_steps import store

        row = store.install(db, people["owner"], copy.deepcopy(CLOUDFLARE), None)
        db.commit()
    made = client.post(f"{SECTION}/{row.id}/edit", data={"csrf_token": form_token(client, SECTION)})
    draft_id = int(made.headers["location"].rsplit("/", 1)[1])
    read = client.get(_draft(client, draft_id), headers=API).json()
    assert read["data"]["version"] == "1.2.1" and read["from_version"] == "1.2.0" and read["problems"] == []


def test_save_with_the_revision_and_409_on_an_older_one(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    read = client.get(_draft(client, draft_id), headers=API).json()
    assert read["revision"] == 1 and read["problems"]  # no block yet
    data = dict(read["data"], name="Shop")
    saved = client.put(_draft(client, draft_id), json={"data": data, "revision": 1}, headers=API)
    assert saved.status_code == 200 and saved.json()["revision"] == 2
    stale = client.put(_draft(client, draft_id), json={"data": dict(data, name="Other"), "revision": 1}, headers=API)
    assert stale.status_code == 409 and stale.json()["error"] == "changed"
    assert client.get(_draft(client, draft_id), headers=API).json()["data"]["name"] == "Shop"


def test_a_body_over_2_mb_or_not_json_saves_nothing(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    big = client.put(_draft(client, draft_id), content=b'{"data": {"x": "' + b"x" * (2 * 1024 * 1024) + b'"}, "revision": 1}',
                     headers={**API, "Content-Type": "application/json"})
    assert big.status_code == 413
    broken = client.put(_draft(client, draft_id), content=b"{not json", headers={**API, "Content-Type": "application/json"})
    assert broken.status_code == 422
    assert client.get(_draft(client, draft_id), headers=API).json()["revision"] == 1


def test_preview_describes_the_step_as_the_editor_reads_it(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    assert client.post(f"{_draft(client, draft_id)}/preview", json={}, headers=API).status_code == 422  # not yet a step
    client.put(_draft(client, draft_id), json={"data": copy.deepcopy(CLOUDFLARE), "revision": 1}, headers=API)
    shown = client.post(f"{_draft(client, draft_id)}/preview", json={}, headers=API)
    assert shown.status_code == 200, shown.text
    names = [param["name"] for param in shown.json()["type"]["params"]]
    assert names[0] == "operation" and "zone" in names
    assert "custom:community.cloudflare@1.2.0" not in nodes.REGISTRY  # a preview installs nothing


def test_install_from_the_api_and_the_draft_goes(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    refused = client.post(f"{_draft(client, draft_id)}/install", json={}, headers=API)
    assert refused.status_code == 422
    client.put(_draft(client, draft_id), json={"data": copy.deepcopy(CLOUDFLARE), "revision": 1}, headers=API)
    done = client.post(f"{_draft(client, draft_id)}/install", json={}, headers=API)
    assert done.status_code == 200, done.text
    assert done.json()["installed"] == {"id": "community.cloudflare", "version": "1.2.0"}
    assert "custom:community.cloudflare@1.2.0" in nodes.REGISTRY
    assert client.get(_draft(client, draft_id), headers=API).status_code == 404


def test_export_gives_the_file_and_delete_drops_the_draft(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    client.put(_draft(client, draft_id), json={"data": copy.deepcopy(CLOUDFLARE), "revision": 1}, headers=API)
    exported = client.get(f"{_draft(client, draft_id)}/export", headers=API)
    assert exported.status_code == 200 and json.loads(exported.text) == CLOUDFLARE
    assert 'filename="community.cloudflare-1.2.0.flowyard-step.json"' in exported.headers["content-disposition"]
    assert client.delete(_draft(client, draft_id), headers=API).status_code == 204
    with client.app.state.database.session() as db:
        assert db.scalars(select(CustomStepDraft)).all() == []


def test_members_get_nothing(client, world):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    sign_in(client, people["mia"])
    assert client.get(SECTION).status_code == 403
    assert client.get(f"/custom-steps/drafts/{draft_id}").status_code == 403
    assert client.get(_draft(client, draft_id), headers=API).status_code == 403
    assert client.put(_draft(client, draft_id), json={"data": {}, "revision": 1}, headers=API).status_code == 403
    for route in ("preview", "install"):
        assert client.post(f"{_draft(client, draft_id)}/{route}", json={}, headers=API).status_code == 403
    assert client.delete(_draft(client, draft_id), headers=API).status_code == 403


@pytest.mark.parametrize("revision", [-1, 2**31, 10**30, 1.5, "x", None])
def test_a_revision_that_is_none_is_said(client, world, revision):  # noqa: F811
    people, _ids = world
    sign_in(client, people["owner"])
    draft_id = _new(client)
    answer = client.put(_draft(client, draft_id), headers=API, json={"data": {}, "revision": revision})
    assert answer.status_code == 422, answer.text
