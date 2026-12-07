# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 2: an installed custom step is kept (custom_steps, migration 0046) and is a step type like any other:
in the registry, in the editor's list of steps, with its fields and its credential's slot."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy.exc import IntegrityError

from flowyard import nodes
from flowyard.custom_steps import registry
from flowyard.models import CustomStep
from tests.test_custom_step_format import CLOUDFLARE


@pytest.fixture
def installed(client):
    database = client.app.state.database
    with database.session() as db:
        db.add(CustomStep(step_id="community.cloudflare", version="1.2.0", data=copy.deepcopy(CLOUDFLARE)))
        db.commit()
        registry.refresh(db)
    yield database
    with database.session() as db:
        db.query(CustomStep).delete()
        db.commit()
        registry.refresh(db)


def test_an_installed_step_is_a_step_type(installed):
    found = nodes.REGISTRY[registry.type_of("community.cloudflare", "1.2.0")]
    assert found.type == "custom:community.cloudflare@1.2.0" and found.label == "Cloudflare" and found.group == "action"
    names = [param["name"] for param in found.params]
    assert names == ["operation", "zone"]
    operation = found.params[0]
    assert [choice for choice in operation["choices"]] == ["zones", "purge"] and operation["default"] == "zones"
    assert found.params[1]["shown_when"] == {"operation": ["purge"]}  # only the operations that use it
    assert found.credential_slots == [{"name": "auth", "label": "Sign-in", "types": ["bearer"]}]  # an http block signs in


def test_the_editor_lists_it_and_a_deleted_one_goes(installed):
    listed = {one["type"]: one for one in nodes.describe()}
    step = listed["custom:community.cloudflare@1.2.0"]
    assert step["icon"] == "httpRequest" and step["custom"] == {"id": "community.cloudflare", "version": "1.2.0"}
    assert listed["httpRequest"]["custom"] is None
    with installed.session() as db:
        db.query(CustomStep).delete()
        db.commit()
        registry.refresh(db)
    assert "custom:community.cloudflare@1.2.0" not in nodes.REGISTRY and "httpRequest" in nodes.REGISTRY


def test_one_version_of_a_step_is_one_content(installed):
    with installed.session() as db:
        db.add(CustomStep(step_id="community.cloudflare", version="1.2.0", data={}))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_a_step_of_one_operation_shows_its_fields_without_a_choice():
    data = copy.deepcopy(CLOUDFLARE)
    data["operations"] = [data["operations"][1]]
    found = registry.node_type(data)
    assert [param["name"] for param in found.params] == ["zone"] and "shown_when" not in found.params[0]
