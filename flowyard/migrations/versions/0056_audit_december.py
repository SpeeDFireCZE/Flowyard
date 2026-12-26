# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit of 24. 12. 2026

- mail_states.mailbox, to_move and failing_since: a mail is moved away only once every other look at its folder had it.
- notification_states.waits: what works again waits to be told once it did not fail for a while.
- jira_webhooks.site and address: where a webhook was registered, so no other one is removed by its number.
- users, groups and workflows on SQLite: a number is never given twice (as executions and credentials). A step names
  them by number, and a draft or a waiting run called the workflow that got a deleted one's.
- api_keys.scopes: a key that reads workflows reads the runs too, which are an area of their own now (executions:read; they
  came with workflows:read, and the area Runs opened nothing).
- schedule_states.signature: no longer with the workflow's version; emptied, so the first look takes each as it is.
- users.directory_number: the directory's own number of an entry, which stays when it is moved; and the names of its
  entries (users.external_id, the mappings, the required group) in one form of RFC 4514 (auth/dn.py).
- users.email without the marks nobody sees round it: they go from what is typed now, and nobody found the account.
- approvals.answered_by: who answered a request by name; the email that stood beside it was read by whoever may answer too.
- Steps saved before do what they did (versions, drafts, runs under way): a webhook with the first switch for a token asks
  for one, a body beside GET and a pattern beside Now, which nothing read, go.
- form_sends.execution_id gets an index: a run deleted looked through every form of the last day.
- workflow_drafts.page and revision: which open page of the editor wrote a draft last, so another one never writes over it.
- Columns nothing read go: jira_webhooks.signed, form_sends.node_id, chat_places.last_look_at, run_files.created_at,
  audit_events.request_id, oauth_tokens.updated_at, user_sessions.mfa_passed, insights_rollups.other_runs (runs in UAT and
  by hand counted before 3. 12. 2026, before the first release), and who installed a custom step or wrote its draft last
  (the audit log says it).

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-24 23:40:00.000000
"""
from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

from flowyard import accounts
from flowyard.auth import dn
from flowyard.models.base import UTCDateTime

revision = '0056'
down_revision = '0055'
branch_labels = None
depends_on = None

GONE = (("form_sends", "node_id"), ("chat_places", "last_look_at"), ("insights_rollups", "other_runs"), ("user_sessions", "mfa_passed"),
        ("run_files", "created_at"), ("audit_events", "request_id"), ("oauth_tokens", "updated_at"),
        ("custom_steps", "installed_at"))
GONE_PEOPLE = (("custom_steps", "installed_by"), ("custom_step_drafts", "updated_by"))
# (table, only the rows in one of these states) of what holds a definition
DEFINITIONS = (("workflow_versions", ()), ("workflow_drafts", ()), ("webhook_tests", ()),
               ("executions", ("queued", "running", "waiting")))
NEVER_TWICE = {"users": "user", "groups": "group", "workflows": "workflow"}  # and their names in the audit log


def _number_once(once: bool) -> None:
    """SQLite's tables made again with AUTOINCREMENT, or without it; PostgreSQL's sequences never go back."""
    if op.get_bind().dialect.name == "sqlite":
        for table, kind in NEVER_TWICE.items():
            with op.batch_alter_table(table, recreate="always", table_kwargs={"sqlite_autoincrement": once}):
                pass
            if once:  # above every number the audit log knows: one deleted before today is not given again either
                op.execute("UPDATE sqlite_sequence SET seq = max(seq, (SELECT coalesce(max(CAST(target_id AS INTEGER)), 0) "
                           f"FROM audit_events WHERE target_type = '{kind}')) WHERE name = '{table}'")


def _runs_are_an_area(added: bool) -> None:
    """Every key goes on reading what it read."""
    keys = sa.table("api_keys", sa.column("id", sa.Integer), sa.column("scopes", sa.JSON))
    for key_id, scopes in op.get_bind().execute(sa.select(keys.c.id, keys.c.scopes)).all():
        if isinstance(scopes, list) and "workflows:read" in scopes and ("executions:read" in scopes) is not added:
            new = [one for one in scopes if one != "executions:read"]
            if added:
                new.insert(new.index("workflows:read") + 1, "executions:read")
            op.execute(keys.update().where(keys.c.id == key_id).values(scopes=new))


def _one_form(name: str) -> str:
    """A name in the directory as it is kept from now on; one that was none stays."""
    try:
        return dn.normalize(name)
    except ValueError:
        return name


def _names_in_one_form() -> None:
    """Accounts, mappings and the required group: "\\2c" and "\\," were two names for one entry."""
    connection = op.get_bind()
    users = sa.table("users", sa.column("id", sa.Integer), sa.column("auth_source", sa.String), sa.column("external_id", sa.String))
    known = {name: number for number, name in connection.execute(
        sa.select(users.c.id, users.c.external_id).where(users.c.auth_source == "ldap", users.c.external_id.is_not(None)))}
    for name, number in list(known.items()):
        new = _one_form(name)
        if new != name and new not in known:
            known[new] = number
            op.execute(users.update().where(users.c.id == number).values(external_id=new))
    settings = sa.table("settings", sa.column("key", sa.String), sa.column("value", sa.Text))
    stored = dict(connection.execute(sa.select(settings.c.key, settings.c.value).where(
        settings.c.key.in_(("ldap.mappings", "ldap.required_group")))).all())
    if stored.get("ldap.required_group"):
        stored["ldap.required_group"] = _one_form(stored["ldap.required_group"])
    try:
        rows = json.loads(stored.get("ldap.mappings") or "[]")
        stored["ldap.mappings"] = json.dumps([{**row, "group": _one_form(str(row.get("group", "")))} for row in rows])
    except (ValueError, TypeError, AttributeError):  # no list of mappings: the settings read it as none
        stored.pop("ldap.mappings", None)
    for key, value in stored.items():
        op.execute(settings.update().where(settings.c.key == key).values(value=value))


def _addresses_as_typed() -> None:
    users = sa.table("users", sa.column("id", sa.Integer), sa.column("email", sa.String))
    known = dict(op.get_bind().execute(sa.select(users.c.email, users.c.id)).all())
    for email, number in list(known.items()):
        new = accounts.normalize_email(email)
        if new not in known:
            known[new] = number
            op.execute(users.update().where(users.c.id == number).values(email=new))


def _who_answered_by_name() -> None:
    requests = sa.table("approvals", sa.column("id", sa.Integer), sa.column("answered_by", sa.Text))
    for number, by in op.get_bind().execute(sa.select(requests.c.id, requests.c.answered_by).where(
            requests.c.answered_by.like("% (%@%)"))).all():
        op.execute(requests.update().where(requests.c.id == number).values(answered_by=by[:by.rindex(" (")]))


def _without_body(call: dict[str, Any], *methods: str) -> bool:
    """A body beside one of these methods was never sent; now one goes with every method."""
    if str(call.get("method") or "GET").strip().upper() not in methods or call.get("body") is None:
        return False
    del call["body"]
    return True


def _as_it_ran(node: Any) -> bool:
    """The step changed so that it does what it did; whether it was."""
    kind, params = (node.get("type"), node.get("params")) if isinstance(node, dict) else (None, None)
    if not isinstance(params, dict):
        return False
    if kind == "httpRequest":
        return _without_body(params, "GET", "HEAD")
    if kind == "akamai":
        return _without_body(params, "GET", "DELETE")
    if kind == "dateTime" and params.get("operation") in (None, "now", "add", "subtract") and params.get("pattern"):
        del params["pattern"]
        return True
    if kind == "webhookTrigger" and "require_token" in params:  # the first way to ask for a token
        if params.pop("require_token") is True and params.get("auth") not in ("none", "token", "basic", "hmac"):
            params["auth"] = "token"
        return True
    return False


def _steps_as_they_ran() -> None:
    connection = op.get_bind()
    for name, only in DEFINITIONS:
        table = sa.table(name, sa.column("id", sa.Integer), sa.column("status", sa.String), sa.column("definition", sa.JSON))
        ids = connection.execute(sa.select(table.c.id).where(*([table.c.status.in_(only)] if only else []))).scalars().all()
        for number in ids:  # one at a time: a version may take megabytes
            made = connection.execute(sa.select(table.c.definition).where(table.c.id == number)).scalar()
            steps = made.get("nodes") if isinstance(made, dict) else None
            if isinstance(steps, list) and any([_as_it_ran(one) for one in steps]):
                connection.execute(table.update().where(table.c.id == number).values(definition=made))


def upgrade() -> None:
    with op.batch_alter_table("mail_states") as batch:
        batch.add_column(sa.Column("mailbox", sa.String(64), nullable=True))
        batch.add_column(sa.Column("to_move", sa.JSON(none_as_null=True), nullable=True))
        batch.add_column(sa.Column("failing_since", UTCDateTime(), nullable=True))
    with op.batch_alter_table("notification_states") as batch:
        batch.add_column(sa.Column("waits", sa.JSON(none_as_null=True), nullable=True))
    with op.batch_alter_table("jira_webhooks") as batch:
        batch.add_column(sa.Column("site", sa.Text(), nullable=True))
        batch.add_column(sa.Column("address", sa.Text(), nullable=True))
        batch.drop_column("signed")
    for table, column in GONE:
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)
    for table, column in GONE_PEOPLE:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(op.f(f"fk_{table}_{column}_users"), type_="foreignkey")
            batch.drop_column(column)
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("directory_number", sa.String(64), nullable=True))
        batch.create_unique_constraint(op.f("uq_users_directory_number"), ["directory_number"])
    _names_in_one_form()
    _addresses_as_typed()
    _who_answered_by_name()
    _steps_as_they_ran()
    op.create_index(op.f("ix_form_sends_execution_id"), "form_sends", ["execution_id"])
    with op.batch_alter_table("workflow_drafts") as batch:
        batch.add_column(sa.Column("page", sa.String(36), nullable=False, server_default=""))
        batch.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE schedule_states SET signature = ''")
    _runs_are_an_area(True)
    _number_once(True)


def downgrade() -> None:
    _number_once(False)
    _runs_are_an_area(False)
    op.drop_index(op.f("ix_form_sends_execution_id"), "form_sends")
    with op.batch_alter_table("workflow_drafts") as batch:
        batch.drop_column("revision")
        batch.drop_column("page")
    for table, column in GONE_PEOPLE:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column(column, sa.Integer(), nullable=True))
            batch.create_foreign_key(op.f(f"fk_{table}_{column}_users"), "users", [column], ["id"], ondelete="SET NULL")
    for table, column in (("run_files", "created_at"), ("oauth_tokens", "updated_at"), ("custom_steps", "installed_at")):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column(column, UTCDateTime(), nullable=False, server_default=sa.func.now()))
    with op.batch_alter_table("form_sends") as batch:
        batch.add_column(sa.Column("node_id", sa.String(64), nullable=False, server_default=""))
    with op.batch_alter_table("chat_places") as batch:
        batch.add_column(sa.Column("last_look_at", UTCDateTime(), nullable=True))
    with op.batch_alter_table("users") as batch:
        batch.drop_constraint(op.f("uq_users_directory_number"), type_="unique")
        batch.drop_column("directory_number")
    with op.batch_alter_table("user_sessions") as batch:
        batch.add_column(sa.Column("mfa_passed", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("audit_events") as batch:
        batch.add_column(sa.Column("request_id", sa.String(64), nullable=True))
    with op.batch_alter_table("insights_rollups") as batch:
        batch.add_column(sa.Column("other_runs", sa.BigInteger(), nullable=False, server_default="0"))
    with op.batch_alter_table("jira_webhooks") as batch:
        batch.add_column(sa.Column("signed", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.drop_column("address")
        batch.drop_column("site")
    with op.batch_alter_table("notification_states") as batch:
        batch.drop_column("waits")
    with op.batch_alter_table("mail_states") as batch:
        batch.drop_column("failing_since")
        batch.drop_column("to_move")
        batch.drop_column("mailbox")
