# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 2: an installed custom step is kept (custom_steps, migration 0046) and is a step type like any other:
in the registry, in the editor's list of steps, with its fields and its credential's slot."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from flowyard import nodes
from flowyard.custom_steps import format as step_format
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


@pytest.mark.parametrize(("block", "kind"), [
    ({"use": "smb", "operation": "list", "path": "/"}, "smb"), ({"use": "ssh", "command": "uptime"}, "ssh"),
    ({"use": "sql", "query": "SELECT 1"}, "postgres")])
def test_a_step_that_connects_by_a_protocol_needs_its_credential(block, kind):
    """Only an HTTP block that signs in counted: a step of SMB blocks went to production without its credential, and the
    first run failed (audit of 24. 12. 2026)."""
    data = {"format": 1, "id": "acme.files", "version": "1.0.0", "name": "Files", "credential": {"kind": kind},
            "operations": [{"name": "list", "label": "List", "blocks": [block]}]}
    found = registry.node_type(data)
    assert found.credential_slots == [{"name": "auth", "label": "Sign-in", "types": [kind]}]
    data["operations"][0]["blocks"] = [{"use": "http", "method": "GET", "url": "https://x"}]
    assert registry.node_type(data).credential_slots[0]["optional"] is True


def test_only_the_operations_that_sign_in_ask_for_the_credential(monkeypatch):
    """A workflow that uses the other one could be saved to production no more (review of the audit's changes)."""
    from flowyard import definitions
    from tests._engine import definition, edge, node

    data = {"format": 1, "id": "test.nas", "version": "1.0.0", "name": "NAS", "allowed": {"http": ["status.example.com"], "smb": ["nas"]},
            "credential": {"kind": "smb"}, "operations": [
                {"name": "status", "label": "Its status", "blocks": [{"use": "http", "url": "https://status.example.com/"}]},
                {"name": "files", "label": "Files", "blocks": [{"use": "smb", "operation": "list", "path": "/"}]}]}
    step = registry.node_type(data)
    monkeypatch.setitem(nodes.REGISTRY, step.type, step)

    def missing(**params):
        flow = definition([node("m", "manualTrigger", "Start"), node("x", step.type, "NAS", params, 200)], [edge("m", "x")])
        return [one.field for one in definitions.check(flow, full=True)[0]]

    assert missing(operation="status") == [] and missing(operation="files") == ["auth"]


def test_the_editor_s_tests_update_a_step_as_the_server_describes_it():
    """customUpdates.test.js updated steps of a shape no server sends (choices as plain texts), so nobody saw that an
    update put every choice back to its first (audit of 24. 12. 2026): its types are those made of its files here."""
    cases = json.loads((Path(__file__).resolve().parents[1] / "frontend/src/customUpdates.cases.json").read_text(encoding="utf-8"))
    made = [nodes.describe_one(registry.node_type(step_format.check(data))) for data in cases["files"]]
    assert json.loads(json.dumps(made)) == cases["types"]
