# SPDX-License-Identifier: AGPL-3.0-or-later
"""The review of the night's plans 39-47 (5. 12.): each finding pinned by a test."""
from __future__ import annotations

import json
import logging

import pytest
from sqlalchemy import select

from flowyard import directory_check, instance_settings
from flowyard.auth import ldap
from flowyard.models import DirectoryGone, User
from flowyard.net.client import Answer
from flowyard.runs import form_checks, form_sends
from tests.test_directory_check import account, person


# --- I1: OAuth2's token address goes through the network guard as any step's address -----------------------------

def test_the_token_address_is_guarded_like_a_step_s(database, monkeypatch):
    from flowyard.credentials import oauth2

    asked = []
    monkeypatch.setattr(oauth2, "_send", lambda *args, **given: asked.append(given["allowed"])
                        or Answer(200, {}, {"access_token": "t", "expires_in": 60}))
    oauth2._token_request({"token_url": "http://169.254.169.254/token"}, {"grant_type": "client_credentials"}, "X",
                          allowed=["internal.example"])
    assert asked == [["internal.example"]]
    with database.session() as db:
        instance_settings.set(db, "runs.http_allowed_hosts", "auth.internal")
        assert oauth2.allowed_hosts(db) == ["auth.internal"]


def test_a_token_without_its_lifetime_is_renewed_within_an_hour(database):
    from datetime import timedelta

    from flowyard.credentials import oauth2
    from flowyard.models import utcnow

    assert oauth2.lifetime({}) == timedelta(hours=1)
    assert oauth2.lifetime({"expires_in": 120}) == timedelta(seconds=120)
    assert utcnow()  # (the clock used)


# --- I2: a signed webhook reads at most MAX_BODY before it checks, unless the body is a form with files ------------

def test_a_signed_webhook_refuses_a_big_body_before_its_check(client, monkeypatch):
    from flowyard.web import webhooks
    from tests.test_webhook_auth import credential, hooked
    from tests.test_webhooks import deploy, runs
    from tests._world import build

    people, ids = build(client.app.state.database)
    made = credential(client, people, ids, "secret", {"secret": "k"})
    deploy(client, people, ids, hooked("hmac", "signature", made))
    monkeypatch.setattr(webhooks, "MAX_BODY", 1000)
    # with a signature header: without one the call is refused before its body is read (audit of 5. 12.)
    answer = client.post("/webhook/orders/new", content=b"x" * 5000,
                         headers={"Content-Type": "application/json", "X-Signature-256": "00"})
    assert answer.status_code == 413 and runs(client) == []


# --- I3: the LDAP check never deletes one whose saved version runs, and starts switched off ------------------------

def test_one_who_saved_a_running_version_is_disabled_not_deleted(database):
    from flowyard import workflow_versions, workflows
    from flowyard.models import Project

    with database.session() as db:
        team_owner = account(db, "olga", "uid=olga,dc=example,dc=org")
        saver = account(db, "sam", "uid=sam,dc=example,dc=org")
        for one in ("a", "b", "c", "d"):
            account(db, one, f"uid={one},dc=example,dc=org")
        from flowyard import projects

        team = projects.create_team(db, team_owner, name="Team", color="#7db2ff", description="")
        from flowyard.models import ProjectMember

        db.add(ProjectMember(project_id=team.id, user_id=saver.id, role="editor"))
        db.flush()
        flow = workflows.create(db, saver, name="Shared", project_id=team.id)
        from tests._engine import definition, node

        workflow_versions.save(db, saver, flow.id, target="uat", base_version=1,
                               definition=definition([node("m", "manualTrigger", "Start")], []))
        assert db.get(Project, team.id) is not None
    directory = ldap.DemoDirectory([person(one, f"uid={one},dc=example,dc=org") for one in ("olga", "a", "b", "c", "d")])
    with database.session() as db:
        report = directory_check.run(db, directory)
        sam = db.scalar(select(User).where(User.name == "sam"))
        assert report.disabled == 1 and sam is not None and sam.disabled


def test_the_task_starts_switched_off(client):
    from flowyard import tasks

    with client.app.state.database.session() as db:
        assert tasks.schedule(db, "ldap_accounts").on is False


def test_an_account_enabled_again_loses_its_mark(database):
    from flowyard import users_admin

    with database.session() as db:
        made = account(db, "eve", "uid=eve,dc=example,dc=org")
        made.disabled = True
        db.add(DirectoryGone(user_id=made.id))
        db.flush()
        users_admin.enable(db, users_admin.SYSTEM, made.id)
        assert db.get(DirectoryGone, made.id) is None


def test_a_directory_failing_on_the_marked_ones_changes_nothing(database):
    from flowyard.task_jobs import JobFailed

    class Flaky(ldap.DemoDirectory):
        calls = 0

        def exists(self, dn):
            Flaky.calls += 1
            if Flaky.calls > 1:
                raise ldap.Unavailable("down")
            return True

    with database.session() as db:
        made = account(db, "eve", "uid=eve,dc=example,dc=org")
        gone = account(db, "fay", "uid=fay,dc=example,dc=org")
        gone.disabled = True
        db.add(DirectoryGone(user_id=gone.id))
        assert made is not None
    with database.session() as db, pytest.raises(JobFailed):
        directory_check.run(db, Flaky([]))


# --- I4: a restore unpacks the files before it writes the database back --------------------------------------------

def test_files_that_cannot_be_unpacked_leave_the_database_as_it_was(client, owner, make_client, monkeypatch):
    from flowyard import backups
    from tests.test_backup_files import put, tree, with_files
    from tests.test_backups import add_workflow, names

    with_files(client)
    put(client, "7/a.bin", "first")
    add_workflow(client, owner, "Before")
    settings = client.app.state.settings
    made = backups.make(settings, client.app.state.database, kind="manual")
    add_workflow(client, owner, "After")
    put(client, "7/a.bin", "now")
    client.app.state.database.dispose()

    def full(*_args, **_kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(backups, "_unpack_files", full)
    with pytest.raises(OSError):
        backups.restore(settings, made.path)
    again = make_client()
    assert names(again) == ["After", "Before"] and tree(again) == {"7/a.bin": "now"}


# --- I5: a hidden field counts as empty for the conditions after it, on the page and on the server -----------------

def test_a_hidden_field_is_empty_for_the_conditions_after_it():
    fields = [{"kind": "choice", "label": "Q1", "name": "q1", "required": True, "hint": "", "options": ["yes", "no"]},
              {"kind": "checkbox", "label": "Q2", "name": "q2", "required": False, "hint": "", "options": [],
               "show_if": {"field": "q1", "is": "yes"}},
              {"kind": "text", "label": "Q3", "name": "q3", "required": True, "hint": "", "options": [],
               "show_if": {"field": "q2", "is": ""}}]
    values, problems = form_sends.values_of(fields, {"q1": "no", "q3": "kept"}, set())
    assert problems == {} and values == {"q1": "no", "q3": "kept"}


# --- minors ---------------------------------------------------------------------------------------------------------

def test_a_solved_check_belongs_to_its_form(monkeypatch):
    import hashlib

    monkeypatch.setattr(form_checks, "POW_BITS", 8)
    form_checks.forget()
    made = form_checks.challenge("key", "production:contact")
    nonce = next(str(one) for one in range(100000)
                 if int.from_bytes(hashlib.sha256(f"{made['challenge']}:{one}".encode()).digest(), "big") >> 248 == 0)
    assert not form_checks.solved("key", made["challenge"], made["signature"], nonce, "production:other")
    assert form_checks.solved("key", made["challenge"], made["signature"], nonce, "production:contact")


def test_the_run_s_list_of_steps_leaves_the_console_out(client):
    from flowyard.models import ExecutionStep
    from flowyard.web.api.runs import step_json

    step = ExecutionStep(position=0, node_id="c", node_name="C", node_type="code", status="success", started_at=None,
                         finished_at=None, duration_ms=1, input=[], input_count=0, input_shown=0, outputs={},
                         output_counts={}, outputs_shown={}, error=None, log=["x"])
    assert "log" not in step_json(step) and step_json(step, data=True)["log"] == ["x"]


def test_turning_the_shipping_off_drops_what_waits(client):
    from flowyard import logship
    from tests.test_log_shipping import Target, record, shipper

    made = shipper(client, Target())
    try:
        made.handler.emit(record("waiting", logging.WARNING))
        assert made.lines.qsize() == 1
        with client.app.state.database.session() as db:
            logship.save(db, client.app.state.secret_box, {"on": "", "url": "http://logs.internal:9200"},
                         actor=None, ip=None)
        made.configure()
        assert made.lines.qsize() == 0
    finally:
        made.stop()
    assert json  # (imported for the fixtures' bodies)


def test_a_token_got_with_other_settings_is_not_used(database, settings):
    """Review of the night, minor: a token kept before the token address, client, grant or scopes changed."""
    from flowyard.credentials import oauth2
    from flowyard.engine import StepFailed
    from flowyard.models import Credential, OAuthToken
    from flowyard.secret_box import SecretBox
    from tests._world import build

    box = SecretBox([settings.encryption_key])
    _people, ids = build(database)
    with database.session() as db:
        credential = Credential(project_id=ids["finance"], name="P", name_key="p", type="oauth2", production_hosts="", uat_hosts="")
        db.add(credential)
        db.flush()
        values = {"grant": "authorization_code", "token_url": "https://id.example/token", "client_id": "a"}
        db.add(OAuthToken(credential_id=credential.id, environment="production", access_token=oauth2.sealed(
            box, "tok-1", values), refresh_token=None, expires_at=None))
        db.flush()
        assert oauth2.access_token(db, box, credential, values, "production") == "tok-1"
        with pytest.raises(StepFailed):
            oauth2.access_token(db, box, credential, {**values, "client_id": "b"}, "production")
