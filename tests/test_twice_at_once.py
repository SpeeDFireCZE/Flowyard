# SPDX-License-Identifier: AGPL-3.0-or-later
"""The same form sent twice at once: a double click, or two admins (the audit of 24. 12. 2026). Every route runs beside the
others, so both look before either writes, and meet at their first write; where one waits for the other, it goes on after
a moment. The second may be told that the name is taken or the thing is gone, never that something went wrong."""
from __future__ import annotations

import re
import threading

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from flowyard import accounts, password_links, users_admin
from flowyard.custom_steps import store as step_store
from flowyard.models import (ApiKey, AuditEvent, Credential, CredentialMember, CustomStep, Group, OidcProvider, Project, ProjectMember, ProjectVariable, SecretStore,
                             User, Workflow, WorkflowMember)
from flowyard.secrets import vault
from tests._world import API, Beside, build, sign_in
from tests.conftest import form_token
from tests.test_forms import FIELD_TAGS, Page

TOGETHER = 0.25  # seconds one waits for the other
# forms that act on the instance itself, or ask somebody outside
NOT_TWICE = re.compile(r"/(run|restore|update|restart|check|move|test|test-webhook)$|/setup/|/tasks/backup$")


class Both:
    """The first write of each of the two waits here for the other's."""

    def __init__(self) -> None:
        self.there: set[int] = set()
        self.all = threading.Condition()

    def meet(self) -> None:
        me = threading.current_thread()
        if not me.name.startswith("twice"):
            return
        with self.all:
            if len(self.there) < 2 and me.ident not in self.there:  # each waits once
                self.there.add(me.ident)
                self.all.notify_all()
                self.all.wait_for(lambda: len(self.there) >= 2, TOGETHER)


@pytest.fixture
def twice(client, monkeypatch, caplog):
    """Sends a form (or a request of the API) twice at once; twice.wrong: what ended otherwise than it should."""
    execute, flush, now = Session.execute, Session.flush, [Both()]

    def executed(self, statement, *given, **more):
        if getattr(statement, "is_dml", False):
            now[0].meet()
        return execute(self, statement, *given, **more)

    def flushed(self, *given, **more):
        if self.new or self.deleted or any(self.is_modified(one) for one in self.dirty):
            now[0].meet()
        return flush(self, *given, **more)

    monkeypatch.setattr(Session, "execute", executed)
    monkeypatch.setattr(Session, "flush", flushed)

    def send(path, fields=None, *, method="POST", json=None, holds=True):
        """`holds`: one of the two is to go through; else both may be told why not."""
        def one():
            if json is not None or method != "POST":
                return client.request(method, path, json=json, headers=API).status_code
            return client.post(path, data={"csrf_token": token, **(fields or {})}, follow_redirects=False).status_code

        token = form_token(client, "/account")
        caplog.clear()
        now[0] = Both()
        both = [Beside(one, name=f"twice {number}") for number in range(2)]
        for request in both:
            request.start()
        failed = [error for request in both if (error := request.end())]  # what the test client raises for the page of a 500
        answers = [request.gave for request in both]
        if failed or max(answers) >= 500 or holds and min(answers) >= 400:
            send.wrong.append((path, answers, failed, caplog.text[-1500:]))
        with client.app.state.database.session() as db:
            told = [(one.action, one.target_type, one.target_id, str(one.details)) for one in db.query(AuditEvent).filter(
                AuditEvent.id > send.told, AuditEvent.action.regexp_match("delet|remov|revok|purg|unshar|left|trash"))]
            send.told = db.scalar(select(func.max(AuditEvent.id))) or 0
        if again := {one for one in told if told.count(one) > 1}:
            send.wrong.append((path, answers, "told twice", again))

    send.wrong, send.told = [], 0
    return send


def as_shown(page: Page, form) -> dict[str, str]:
    """What a browser sends of a form nobody touched."""
    fields: dict[str, str] = {}
    for one in page.elements:
        name = one.attrs.get("name")
        if one.tag not in FIELD_TAGS or form not in one.parents or not name or "disabled" in one.attrs:
            continue
        if one.tag == "select":
            chosen = [option for option in page.find("option") if one in option.parents]
            found = next((option for option in chosen if "selected" in option.attrs), chosen[0] if chosen else None)
            fields[name] = (found.attrs.get("value") or "") if found else ""
        elif one.tag == "textarea":
            fields[name] = one.text
        elif one.attrs.get("type") not in ("checkbox", "radio", "file") or "checked" in one.attrs:
            fields[name] = one.attrs.get("value") or ""
    return fields


def test_each_form_of_the_settings(client, twice):
    """As they stand, the first time each is saved."""
    people, ids = build(client.app.state.database)
    sign_in(client, people["owner"])
    first = Page(client.get("/settings").text)
    sections = sorted({match[1] for link in first.find("a") if (match := re.match(r"/settings\?section=([\w-]+)$", link.attrs.get("href") or ""))})
    assert len(sections) > 10
    seen = set()
    for address in ("/account", *(f"/settings?section={name}" for name in sections)):
        page = Page(client.get(address).text)
        for form in page.find("form", method="post"):
            where = form.attrs.get("action") or ""
            wants = [one for one in page.elements if form in one.parents and "required" in one.attrs and not one.attrs.get("value")]
            if where in seen or NOT_TWICE.search(where) or wants or where in ("/logout", "/account/password"):
                continue
            seen.add(where)
            twice(where, as_shown(page, form), holds=False)
    assert len(seen) > 20 and twice.wrong == []


def newest(client, model, *where) -> int:
    with client.app.state.database.session() as db:
        found = db.query(model).filter(*where).order_by(model.id.desc()).first()
        return found.id if found else 0


def test_what_an_admin_makes_and_changes(client, twice, monkeypatch):
    database = client.app.state.database
    people, ids = build(database)
    sign_in(client, people["owner"])
    monkeypatch.setattr(vault.Vault, "test", lambda self: None)
    with database.session() as db:
        db.get(User, people["owner"].id).password_hash = accounts.hash_password("password-of-olivia")

    twice("/settings/email", {"host": "mail.example.com", "port": "", "security": "starttls", "user": "robot", "password": "p", "sender": "f@example.com"})
    ldap = {"server_url": "ldap://directory.example.org", "security": "starttls", "verify_certificate": "1", "bind_dn": "cn=f,dc=x",
            "bind_password": "s-1", "base_dn": "dc=x", "user_filter": "(uid={username})", "email_attribute": "mail", "name_attribute": "cn",
            "group_base_dn": "", "group_filter": "(member={dn})", "required_group": "", "mappings": ""}
    twice("/settings/sign-in/ldap", ldap)
    twice("/settings/sign-in/ldap/enabled", {"enabled": "1"})
    twice("/settings/sign-in/providers", {"name": "SSO", "issuer": "https://idp.example.com/realms/s", "client_id": "f", "client_secret": "s",
                                          "scopes": "openid email profile", "groups_claim": "groups"})
    twice(f"/settings/sign-in/providers/{newest(client, OidcProvider)}/delete")
    connection = {"kind": "vault", "address": "http://127.0.0.1:9", "auth": "token", "token": "t"}
    twice("/settings/secret-stores", {"name": "Ops", **connection})
    store = newest(client, SecretStore)
    twice(f"/settings/secret-stores/{store}", {"name": "Ops 2", **connection})
    twice("/settings/secret-stores/policy", {"store": str(store)})
    twice(f"/settings/secret-stores/{store}/delete")
    twice("/settings/notifications/discord", {"on": "1", "webhook_url": "https://discord.com/api/webhooks/1/x"})
    twice("/settings/api/keys", {"key_name": "Grafana", "mode": "all"})
    twice(f"/settings/api/keys/{newest(client, ApiKey)}/revoke")
    twice("/settings/users", {"name": "New", "email": "new@example.com", "role": "member", "password": "a-good-password-1"})
    new = newest(client, User, User.email == "new@example.com")
    twice(f"/settings/users/{new}/role", {"role": "admin"})
    twice(f"/settings/users/{new}/password", {"password": "another-password-1"})
    twice(f"/settings/users/{new}/api-keys", {"api_keys_override": "allow"})
    twice(f"/settings/users/{new}/disable")
    twice(f"/settings/users/{new}/enable")
    twice("/settings/groups", {"name": "Crew", "description": "", "may_have_api_keys": "1"})
    group = newest(client, Group, Group.name == "Crew")
    twice(f"/settings/groups/{group}", {"name": "Crew 2", "description": "x"})
    twice(f"/settings/groups/{group}/members", {"user_id": str(new)})
    twice(f"/settings/groups/{group}/members/{new}/admin", {"on": "1"})
    twice(f"/settings/groups/{group}/members/{new}/remove")
    twice(f"/settings/groups/{group}/members", {"user_id": str(people["owner"].id)})
    twice(f"/groups/{group}/leave")
    with database.session() as db:
        step_store.install(db, db.get(User, people["owner"].id), {"format": 1, "id": "test.twice", "version": "1.0.0", "name": "Twice", "operations": [
            {"name": "run", "label": "Run", "blocks": [{"use": "items", "from": "{{ [1] }}"}]}]}, None)
    twice(f"/custom-steps/{newest(client, CustomStep)}/delete")
    twice("/account/api-keys", {"key_name": "Mine", "mode": "all", "key_password": "password-of-olivia"})
    twice(f"/settings/groups/{group}/delete")
    twice(f"/settings/users/{new}/delete")
    assert twice.wrong == []


@pytest.mark.parametrize("act", ["a new password", "turned off"])
def test_an_admin_beside_somebody_with_a_link(client, monkeypatch, act):
    """The link's row and the account's were taken the other way round: each waited for the other, and PostgreSQL threw the
    admin's act away."""
    database, begun = client.app.state.database, threading.Event()
    with database.session() as db:
        admin = accounts.create_first_admin(db, email="o@example.com", name="Olivia", password="password-of-olivia").id
        mia = users_admin.create(db, db.get(User, admin), name="Mia", email="mia@example.com", role="member", password="password-of-mia")
        token, mia = password_links.make(db, mia, "reset", actor=None), mia.id
    locked = accounts.locked

    def slow(db, user_id):
        found = locked(db, user_id) if threading.current_thread().name == "admin" else None
        if threading.current_thread().name == "link":
            begun.set()
            threading.Event().wait(0.5)
            found = locked(db, user_id)
        return found

    monkeypatch.setattr(accounts, "locked", slow)

    def by_admin():
        begun.wait(10)
        with database.session() as db:
            actor = db.get(User, admin)
            if act == "a new password":
                users_admin.set_password(db, actor, mia, "password-from-olivia")
            else:
                users_admin.disable(db, actor, mia)

    def with_link():
        with database.session() as db:
            password_links.use(db, token, "password-from-link", "password-from-link", ip=None)

    both = [Beside(with_link, name="link"), Beside(by_admin, name="admin")]
    for one in both:
        one.start()
    assert [one.end() for one in both] == [None, None]


def test_what_an_editor_makes_and_changes(client, twice):
    database = client.app.state.database
    people, ids = build(database)
    sign_in(client, people["owner"])
    otto = people["otto"].id
    twice("/projects", {"project_name": "Twice", "project_color": "#7db2ff", "project_description": ""})
    project = newest(client, Project, Project.name == "Twice")
    twice(f"/projects/{project}", {"project_name": "Twice 2", "project_color": "#7db2ff", "project_description": "x"})
    twice(f"/projects/{project}/members", {"member": f"user-{otto}", "role": "viewer"})
    member = newest(client, ProjectMember, ProjectMember.project_id == project, ProjectMember.user_id == otto)
    twice(f"/projects/{project}/members/{member}", {"role": "editor"})
    twice(f"/projects/{project}/members/{member}/remove")
    twice("/workflows", {"name": "Flow", "project_id": str(project)})
    flow = newest(client, Workflow, Workflow.name == "Flow")
    twice(f"/workflows/{flow}", {"name": "Flow", "description": "d", "tags": "fresh, fresher"})
    twice(f"/workflows/{flow}/members", {"member": f"user-{otto}", "role": "runner"})
    grant = newest(client, WorkflowMember, WorkflowMember.workflow_id == flow, WorkflowMember.user_id == otto)
    twice(f"/workflows/{flow}/members/{grant}", {"role": "editor"})
    twice(f"/workflows/{flow}/members/{grant}/remove")
    step = {"id": "m", "name": "Start", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {}, "credentials": {}, "settings": {}}
    hook = {**step, "id": "w", "name": "Hook", "type": "webhookTrigger", "params": {"path": "twice", "auth": "token"}}
    definition = {"engine_version": 1, "nodes": [step, hook], "edges": [], "settings": {}}
    api = f"/api/v1/workflows/{flow}"
    twice(f"{api}/draft", method="PUT", json={"base_version": 1, "definition": definition})
    twice(f"{api}/pins/m", method="PUT", json={"outputs": {"main": [{"json": {"a": 1}}]}})
    twice(f"{api}/pins/m", method="DELETE")
    twice(f"{api}/save", json={"target": "production", "base_version": 1, "definition": definition})
    twice(f"{api}/webhook-tokens/w", json={"environment": "production"})
    twice(f"{api}/switches", method="PATCH", json={"production": False})
    twice(f"{api}/duplicate", json={})
    twice(f"{api}/move", json={"project_id": ids["finance"]})
    twice(f"{api}/move", json={"project_id": project})
    twice("/credentials", {"project": str(project), "whole_project": "on", "name": "Bank", "type": "bearer", "production_token": "t",
                           "production_hosts": "a.example"})
    credential = newest(client, Credential, Credential.name == "Bank")
    twice(f"/credentials/{credential}", {"whole_project": "on", "name": "Bank 2", "production_token": "u", "production_hosts": "a.example",
                                         "uat_token": "x", "uat_hosts": "a.example"})
    twice(f"/credentials/{credential}/members", {"member": f"user-{otto}", "role": "user"})
    twice(f"/credentials/{credential}/members/{newest(client, CredentialMember, CredentialMember.user_id == otto)}/remove")
    twice(f"/credentials/{credential}/delete")
    twice(f"/projects/{project}/variables", {"variable_name": "rate", "variable_type": "number", "variable_production": "1", "variable_uat_same": "1"})
    variable = newest(client, ProjectVariable)
    twice(f"/projects/{project}/variables/{variable}", {"variable_name": "rate2", "variable_type": "number", "variable_production": "2",
                                                        "variable_uat_same": "1"})
    twice(f"/projects/{project}/variables/{variable}/delete")
    twice(f"/workflows/{flow}/delete")
    twice(f"/settings/trash/workflow/{flow}/restore")
    twice(f"/workflows/{flow}/delete")
    twice(f"/settings/trash/workflow/{flow}/purge")
    with database.session() as db:
        copies = [one.id for one in db.query(Workflow).filter(Workflow.project_id == project, Workflow.deleted_at.is_(None))]
    for copy in copies:
        twice(f"/workflows/{copy}/delete")
    twice(f"/projects/{project}/delete")
    twice(f"/settings/trash/project/{project}/purge")
    assert twice.wrong == []
