# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run in UAT too at the steps Schedule and Email received (plan 28b; the owner, 30. 11.): the migration moves the
workflow's old switch into its UAT version's steps, so every schedule and mailbox that ran in UAT still does."""
from __future__ import annotations

import json

import pytest
import sqlalchemy
from alembic import command

from flowyard import nodes
from flowyard.runs import scheduler
from tests.test_migrations import _migrate


def test_the_steps_carry_the_switch():
    for step in ("scheduleTrigger", "emailTrigger"):
        found = {param["name"]: param for param in nodes.REGISTRY[step].params}
        assert (found["uat_too"]["kind"], found["uat_too"]["default"]) == ("switch", False)


def _definition(*types):
    return {"engine_version": 1, "settings": {}, "edges": [], "nodes": [
        {"id": f"n{index}", "name": f"S{index}", "type": kind, "type_version": 1, "position": [0, 0],
         "params": {"mode": "every"}, "credentials": {}, "settings": {}} for index, kind in enumerate(types)]}


@pytest.mark.empty_database  # it starts from a database with no schema
def test_the_migration_moves_the_switch_into_the_uat_version(database_url):
    """Review Focus 1: a workflow with the switch on and a Schedule step, one with two such steps and an Email
    received, one with none (unchanged, no failure), and one with the switch off (unchanged)."""
    _migrate(database_url, command.upgrade, "0027")
    engine = sqlalchemy.create_engine(database_url)
    flows = {"one": (True, _definition("scheduleTrigger", "set")),
             "two": (True, _definition("scheduleTrigger", "scheduleTrigger", "emailTrigger")),
             "none": (True, _definition("manualTrigger")),
             "off": (False, _definition("scheduleTrigger"))}
    try:
        with engine.begin() as conn:
            conn.execute(sqlalchemy.text(
                "INSERT INTO users (email, name, instance_role, auth_source, disabled, created_at) "
                "VALUES ('m@example.test', 'M', 'owner', 'local', false, CURRENT_TIMESTAMP)"))
            user = conn.execute(sqlalchemy.text("SELECT id FROM users")).scalar()
            conn.execute(sqlalchemy.text(
                "INSERT INTO projects (kind, owner_user_id, name, name_key, color, description, created_at, updated_at) "
                "VALUES ('personal', :u, 'P', 'p', '#000000', '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"), {"u": user})
            project = conn.execute(sqlalchemy.text("SELECT id FROM projects")).scalar()
            for name, (on, content) in flows.items():
                conn.execute(sqlalchemy.text(
                    "INSERT INTO workflows (project_id, name, name_key, description, uat_active, production_active, "
                    "uat_schedule_enabled, time_saved_minutes, created_at, updated_at) VALUES (:p, :n, :n, '', true, "
                    "false, :on, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"), {"p": project, "n": name, "on": on})
                workflow = conn.execute(sqlalchemy.text("SELECT id FROM workflows WHERE name = :n"), {"n": name}).scalar()
                conn.execute(sqlalchemy.text(
                    "INSERT INTO workflow_versions (workflow_id, number, definition, saved_at) "
                    "VALUES (:w, 1, :d, CURRENT_TIMESTAMP)"), {"w": workflow, "d": json.dumps(content)})
                version = conn.execute(sqlalchemy.text("SELECT id FROM workflow_versions WHERE workflow_id = :w"),
                                       {"w": workflow}).scalar()
                conn.execute(sqlalchemy.text("UPDATE workflows SET uat_version_id = :v WHERE id = :w"),
                             {"v": version, "w": workflow})
                if name == "one":  # a newer version, saved to production only, which the editor opens
                    conn.execute(sqlalchemy.text(
                        "INSERT INTO workflow_versions (workflow_id, number, definition, saved_at) "
                        "VALUES (:w, 2, :d, CURRENT_TIMESTAMP)"), {"w": workflow, "d": json.dumps(content)})
    finally:
        engine.dispose()
    _migrate(database_url, command.upgrade, "head")
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.connect() as conn:
            assert "uat_schedule_enabled" not in {c["name"] for c in sqlalchemy.inspect(conn).get_columns("workflows")}
            found = {name: json.loads(text) if isinstance(text, str) else text for name, text in conn.execute(sqlalchemy.text(
                "SELECT w.name, v.definition FROM workflows w JOIN workflow_versions v ON v.id = w.uat_version_id"))}
            stored = conn.execute(sqlalchemy.text(
                "SELECT v.definition FROM workflows w JOIN workflow_versions v ON v.workflow_id = w.id "
                "WHERE w.name = 'one' AND v.number = 2")).scalar()
            newest = [node["params"].get("uat_too") for node in
                      (json.loads(stored) if isinstance(stored, str) else stored)["nodes"]]
    finally:
        engine.dispose()
    said = {name: [node["params"].get("uat_too") for node in content["nodes"]] for name, content in found.items()}
    assert said == {"one": [True, None], "two": [True, True, True], "none": [None], "off": [None]}
    assert newest == [True, None]  # every version of it, also one newer than UAT's (review of plan 28b, I2)
    _migrate(database_url, command.downgrade, "0027")  # back: the column again, no step keeps uat_too (minor 6)
    engine = sqlalchemy.create_engine(database_url)
    try:
        with engine.connect() as conn:
            back = dict(conn.execute(sqlalchemy.text("SELECT name, uat_schedule_enabled FROM workflows")).all())
            kept = [text for (text,) in conn.execute(sqlalchemy.text("SELECT definition FROM workflow_versions"))]
    finally:
        engine.dispose()
    assert back == {"one": True, "two": True, "none": False, "off": False}
    assert all("uat_too" not in (text if isinstance(text, str) else json.dumps(text)) for text in kept)


def test_a_schedule_s_signature_does_not_change_with_the_new_switch():
    """Review of plan 28b, I1: the update must not count every schedule again from now (a missed slot lost)."""
    from zoneinfo import ZoneInfo

    node = {"id": "p", "type": "scheduleTrigger", "params": {"mode": "every", "every": 10, "unit": "minutes"}}
    before = scheduler._signature(node, 4, "production", ZoneInfo("UTC"))
    for switch in (False, True):
        assert scheduler._signature({**node, "params": {**node["params"], "uat_too": switch}}, 4, "production",
                                    ZoneInfo("UTC")) == before
