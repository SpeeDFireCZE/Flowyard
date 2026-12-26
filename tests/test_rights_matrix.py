# SPDX-License-Identifier: AGPL-3.0-or-later
"""The rights matrix: every principal against every action on a project and its workflows, on every
path (design of users and API keys, R4, R5, R7, R11, R12, R16; §7, the rights matrix).

- Principals: the instance's owner and an admin; a project's owner, editor, runner and viewer; an
  editor through a group (and a direct viewer too: the higher role counts); somebody who is no
  member; the owner of a personal project; a stranger who owns another project; and the keys: a
  member's own key, the personal project owner's own key, a service key for everything and one
  that reads only workflows.
- Actions: the overview, the list of projects, a project's list of workflows, the project, a
  workflow, the tags, the members (read), a new workflow, a change, a copy, a move out of the
  project and into it, deleting it, adding a member, another role, removing one, changing and
  deleting the project; and, apart from any project, the directory (users, groups, a group, its
  members) and a new team project.
- Paths: the page, the list fragment (?fragment=list), and the API through a session or a key.
  A key never opens a page and never writes (403 session_required; the start page sends it to
  sign-in, since a key is no session); a session reads the same on the page and in the API.

TABLE says, for each principal, what each action answers on the team project and on the personal
project. Each row then checks:
- the status (and its body: the role's sentence, not_found, session_required, the missing scope);
- what a read shows: a 200 shows the project's or workflow's content, "hide" answers 200 without it;
- content marks: the unique names of projects, workflows and tags, and every e-mail address, are
  in no answer to somebody who may not see them (refused answers included);
- what a write leaves: an allowed one did its change, a refused one changed nothing and recorded
  no audit event.
The check of the check: everything a principal may see shows in at least one of its reads.

One database is prepared per run (module-scoped). Reads use the world's projects as they are;
each write works on fresh copies (a copy of the team project with the same members, a new
workflow in the personal project), and everything it made is deleted after it, so the rows do not
depend on their order."""
# Adapted from Flowyard's prototype (same author): principals x actions, the expected answers by role. The content marks and the check of the check are adapted
# from Jellyscope (tests/test_rights_matrix.py, same author).
from __future__ import annotations

import dataclasses
import html
import io
import itertools
import os
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, exists, func, select, update
from starlette.routing import Match

from flowyard import api_keys, groups, key_selection, projects, roles, web_sessions, workflows
from flowyard.config import load_settings
from flowyard.models import (AuditEvent, Credential, Execution, FormLogin, Group, GroupMember, Project, ProjectMember, Tag, User, Workflow,
                             JiraWebhook, WebhookTest, WebhookToken, WorkflowMember, WorkflowTag, WorkflowVersion, utcnow)
from flowyard.runs import records
from flowyard.text_keys import fold
from flowyard.web import create_app
from flowyard.web.base import SESSION_COOKIE
from tests._routes import flat_routes, key_routes
from tests.conftest import _pg_dsn, _pg_host, _pg_user

TEAM, PERSONAL = "team", "personal"

# --- who --------------------------------------------------------------------------------------------

# A person: (name, role in the instance). The e-mail of each is a content mark (see MARKS).
PEOPLE = {
    "instance_owner": ("Olivia Owner", "admin"),
    "admin": ("Adam Admin", "admin"),
    "project_owner": ("Paul Projectowner", "member"),
    "editor": ("Eda Editor", "member"),
    "runner": ("Rita Runner", "member"),
    "viewer": ("Vera Viewer", "member"),
    "group_editor": ("Gina Groupeditor", "member"),
    "non_member": ("Nora Nonmember", "member"),
    "personal_owner": ("Mia Personal", "member"),
    "stranger": ("Otto Stranger", "member"),
    # Granted the world's team and personal workflows alone (W3): no member of their projects.
    "granted_owner": ("Gary Grantedowner", "member"),
    "granted_viewer": ("Greta Grantedviewer", "member"),
    "granted_editor": ("Gwen Grantededitor", "member"),
}
GRANTED = (("granted_owner", "owner"), ("granted_viewer", "viewer"), ("granted_editor", "editor"))
# The team project's members, people and the group Accounting (Gina is in it: editor through the
# group, viewer directly). Every copy of the project made for a write has them too.
TEAM_PEOPLE = (("project_owner", "owner"), ("editor", "editor"), ("runner", "runner"), ("viewer", "viewer"),
               ("group_editor", "viewer"))
GROUP, GROUP_ROLE = "Accounting", "editor"


@dataclass(frozen=True)
class Principal:
    person: str | None  # the account behind it (a key's owner); None: a service key
    key: str | None = None  # None: a signed-in session; "personal", or a service key's one scope
    limit: str | None = None  # a key limited to one project (TEAM, PERSONAL or "ops"; K1-K3)


PRINCIPALS = {
    **{person: Principal(person) for person in PEOPLE},
    "own_key": Principal("editor", "personal"),
    "personal_owner_key": Principal("personal_owner", "personal"),
    "service_all": Principal(None, "*"),
    "service_workflows": Principal(None, "workflows:read"),
    # Keys limited to a selection: always within their own rights (K3).
    "service_ops": Principal(None, "*", limit="ops"),
    "own_key_team": Principal("editor", "personal", limit=TEAM),
    "personal_owner_team_key": Principal("personal_owner", "personal", limit=TEAM),  # she does not see TEAM
    # Greta's own keys: what she was granted (W3); limited to TEAM, a project she sees nothing of but
    # its shared workflow, it reads that workflow only (review of plan 08, M6).
    "granted_key": Principal("granted_viewer", "personal"),
    "granted_key_team": Principal("granted_viewer", "personal", limit=TEAM),
}
SESSIONS = [name for name, who in PRINCIPALS.items() if who.key is None]

# --- what ---------------------------------------------------------------------------------------------

READS = ("overview", "projects", "list", "project", "workflow", "tags", "members", "wmembers", "definition", "version",
         "versions",
         "runs", "run", "run_step", "run_file", "failure_workflows", "callable_workflows", "test_webhook", "preview",
         "credential", "usable_credentials", "credential_form", "credentials", "webhook_tokens", "mail_looks", "form_login",
         "jira_hooks")
WRITES = ("new", "update", "duplicate", "move_out", "move_in", "delete", "member_add", "member_role", "member_remove",
          "project_update", "project_delete", "wmember_add", "wmember_role", "wmember_remove", "save_uat",
          "save_production", "run_start", "run_cancel", "switch", "listen", "listen_stop", "token_renew", "token_ensure", "form_login_put",
          "jira_forget")
ACTIONS = READS + WRITES

# 200: allowed (a read shows the object; a write answers its success: the API's code, a page's 303);
# hide: 200 without the object (a list); 403: the role is too low (R5: the project's sentence);
# 404: not visible (R5); 422: refused by a rule (a personal project is not changed, deleted or given
# members); key: 403 session_required (a key only reads the routes that ask for one, R11);
# scope: 403 with the missing scope.
# Each row: (on the team project, on the personal project), one cell per action of ACTIONS. A key's
# row is its answer in the API; on a page a key always gets "key".
# A workflow's own members (wmemb, wm+, wmrol, wm-; design of roles and workflow permissions, W3):
# whoever sees the workflow reads them, an owner of it changes them, on a personal project's too.
# A move out goes to the actor's own personal project; a move in comes from there. Moving a workflow
# out and deleting it are an owner's (design of roles and workflow permissions, W2); a move in
# needs the owner of the workflow (the actor's own) and an editor of the team project.
TABLE = {
    #    ovw   prjs  list  prj   flow  tags  memb  wmemb  defn  vers  vlist runs  run   step  file  onfl  call  tstw  prev  cred  ucrd  cform  creds  wtok  mlook flog  jira  new   upd   dup   out   in    del   m+    mrol  m-    pupd  pdel  wm+   wmrol  wm-   suat  sprod  start  stop  swtch  lstn  lstop  wren  wmk  flog+  jfgt
    "instance_owner": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200",
        "hide   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   422   404   404   422   422   200   200   200   200   200   200   200   200   200   200   200   200   200   200"),
    "admin": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200",
        "hide   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   422   404   404   422   422   200   200   200   200   200   200   200   200   200   200   200   200   200   200"),
    "project_owner": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "editor": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   403   200   403   403   403   403   403   403   403   403   403   200   200   200   200   200   200   200   200   200   200   200",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "runner": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   403   200   200   200   200   403   200   403   200   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   200   200   403   200   200   403   403   403   403",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "viewer": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   403   200   200   200   200   403   200   403   200   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403   403",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "group_editor": (
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   403   200   403   403   403   403   403   403   403   403   403   200   200   200   200   200   200   200   200   200   200   200",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "non_member": (
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "personal_owner": (
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404",
        "200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   200   422   404   404   422   422   200   200   200   200   200   200   200   200   200   200   200   200   200   200"),
    "stranger": (
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404",
        "hide   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   hide   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404   404"),
    "granted_owner": (
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   200   404   200   200   hide   200   200   200   200   404   200   403   200   404   200   404   404   404   404   404   200   200   200   200   200   200   200   200   200   200   200   200   200   200",
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   200   404   200   200   hide   200   200   200   200   404   200   403   200   404   200   404   404   404   404   404   200   200   200   200   200   200   200   200   200   200   200   200   200   200"),
    "granted_viewer": (
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   403   404   200   200   hide   403   200   403   200   404   403   403   403   404   403   404   404   404   404   404   403   403   403   403   403   403   403   403   403   403   403   403   403   403",
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   403   404   200   200   hide   403   200   403   200   404   403   403   403   404   403   404   404   404   404   404   403   403   403   403   403   403   403   403   403   403   403   403   403   403"),
    "own_key": (
        "200   200   200   200   200   200   key   key   200   200   200   200   200   200   200   200   200   200   key   200   key   key   200   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "personal_owner_key": (
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "200   200   200   200   200   200   key   key   200   200   200   200   200   200   200   200   200   200   key   200   key   key   200   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "service_all": (
        "200   200   200   200   200   200   key   key   200   200   200   200   200   200   200   200   200   200   key   200   key   key   200   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "service_workflows": (
        "200   scope   200   scope   200   200   key   key   200   200   200   scope   scope   scope   scope   200   200   200   key   scope   key   key   scope   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   scope   404   scope   404   404   key   key   404   404   404   scope   scope   scope   scope   404   404   404   key   scope   key   key   scope   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "service_ops": (
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "own_key_team": (
        "200   200   200   200   200   200   key   key   200   200   200   200   200   200   200   200   200   200   key   200   key   key   200   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "personal_owner_team_key": (
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "granted_editor": (
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   200   404   200   200   hide   200   200   200   200   404   200   403   403   404   403   404   404   404   404   404   403   403   403   200   200   200   200   200   200   200   200   200   200   200",
        "200   hide   404   404   200   404   404   200   200   200   200   200   200   200   200   200   200   200   200   404   200   200   hide   200   200   200   200   404   200   403   403   404   403   404   404   404   404   404   403   403   403   200   200   200   200   200   200   200   200   200   200   200"),
    "granted_key": (
        "200   hide   404   404   200   404   key   key   200   200   200   200   200   200   200   200   200   200   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "200   hide   404   404   200   404   key   key   200   200   200   200   200   200   200   200   200   200   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
    "granted_key_team": (
        "200   hide   404   404   200   404   key   key   200   200   200   200   200   200   200   200   200   200   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key",
        "hide   hide   404   404   404   404   key   key   404   404   404   404   404   404   404   404   404   404   key   404   key   key   hide   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key   key"),
}
# Apart from any project: the directory (R16: names for everybody, e-mails only for owners and
# admins; a group's members only for them) and a new team project (only an owner or admin of the
# instance, R2; anybody else 403 with the reason: there is no project to hide).
INSTANCE_ACTIONS = ("users", "groups", "group", "group_members", "project_create")
MEMBER = "200   200   200   403   200"  # every member of the instance, whatever their projects; makes projects
INSTANCE_TABLE = {
    #                      users grps  group membs new project
    "instance_owner":     "200   200   200   200   200",
    "admin":              "200   200   200   200   200",
    **{person: MEMBER for person, (_name, role) in PEOPLE.items() if role == "member"},
    "own_key":            "200   200   200   key   key",
    "personal_owner_key": "200   200   200   key   key",
    "service_all":        "200   200   200   key   key",
    "service_workflows":  "scope scope scope key   key",
    "service_ops":        "200   200   200   key   key",
    "own_key_team":       "200   200   200   key   key",
    "personal_owner_team_key": "200   200   200   key   key",
    "granted_key":        "200   200   200   key   key",
    "granted_key_team":   "200   200   200   key   key",
}
# The scope the API asks a key for, by action.
SCOPES = {"projects": "projects:read", "project": "projects:read", "credential": "credentials:read",
          **dict.fromkeys(("runs", "run", "run_step", "run_file"), "executions:read"),
          "credentials": "credentials:read", "users": "users:read", "groups": "users:read",
          "group": "users:read"}

# Who may see what: the content marks of each project and the principals allowed to see them.
MARK_TEXTS = {TEAM: ("TeamMarkQZ", "tagteamqz"), PERSONAL: ("PersonalMarkQZ", "tagpersonalqz"),
              "ops": ("OpsMarkQZ", "tagopsqz")}
SEES = {
    TEAM: frozenset({"instance_owner", "admin", "project_owner", "editor", "runner", "viewer", "group_editor",
                     "own_key", "service_all", "service_workflows", "own_key_team", "granted_owner", "granted_viewer",
                     "granted_editor", "granted_key", "granted_key_team"}),
    PERSONAL: frozenset({"instance_owner", "admin", "personal_owner", "personal_owner_key", "granted_owner",
                         "granted_viewer", "granted_editor", "granted_key"}),
    # Otto's project Ops: a team project, so the service keys see it too (R12).
    "ops": frozenset({"instance_owner", "admin", "stranger", "service_all", "service_workflows", "service_ops"}),
}
ROLE_TOO_LOW = "You don't have permission for this in the project. Ask the project's owner."
WORKFLOW_ROLE_TOO_LOW = "You don't have permission for this on the workflow. Ask its owner."
COPY_NEEDS_THE_PROJECT = "A copy is a new workflow of its project: an editor of the project makes it."
MEMBERS_HIDDEN = "Only the admins of the instance see the members of a group."
# The sentence of a 403 apart from any project, by action (in a project: ROLE_TOO_LOW).
INSTANCE_SENTENCES = {"group_members": MEMBERS_HIDDEN}
SESSION_REQUIRED = {"error": "session_required"}
# The definition the save of the matrix sends: complete, so Save to production may take it.
VALID_DEFINITION = {"engine_version": 1, "edges": [], "settings": {}, "nodes": [
    {"id": "t", "name": "Manual trigger", "type": "manualTrigger", "type_version": 1, "position": [0, 0], "params": {},
     "credentials": {}, "settings": {}}]}
RUN_FILE = b"a file of a run"
API_SUCCESS = {"new": 201, "duplicate": 201, "delete": 204, "member_add": 201, "member_remove": 204,
               "project_delete": 204, "project_create": 201, "wmember_add": 201, "wmember_remove": 204,
               "run_start": 202, "listen_stop": 204}


def email(person: str) -> str:
    """Unique, and none part of another ("editor" is in "group_editor")."""
    return f"mark-{person.replace('_', '-')}@example.test"


def expected(principal: str, action: str, target: str | None, path: str) -> str:
    """The cell of the tables for this row; a key on a page (or in a fragment) gets "key"."""
    if PRINCIPALS[principal].key is not None and path != "api":
        return "key"
    if target is None:
        return INSTANCE_TABLE[principal].split()[INSTANCE_ACTIONS.index(action)]
    return TABLE[principal][0 if target == TEAM else 1].split()[ACTIONS.index(action)]


# --- the world --------------------------------------------------------------------------------------

@dataclass
class World:
    client: TestClient
    database: Any
    users: dict[str, int]  # person -> user id
    homes: dict[str, int]  # person -> their personal project
    team: int
    personal: int
    ops: int
    group: int
    auditors: int  # a group with nobody in it, granted the world's workflows (W3): it changes nobody's view
    flows: dict[str, int]  # TEAM, PERSONAL, "ops" -> the workflow of that project
    runs: dict[str, int] = field(default_factory=dict)  # TEAM, PERSONAL -> a run of that workflow
    run_files: dict[str, str] = field(default_factory=dict)  # TEAM, PERSONAL -> a file of that run
    credentials: dict[str, int] = field(default_factory=dict)  # TEAM, PERSONAL -> a credential of that project
    sessions: dict[str, str] = field(default_factory=dict)  # principal -> session cookie
    csrf: dict[str, str] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)  # principal -> API key
    seen: dict[str, list[str]] = field(default_factory=dict)  # principal -> the texts of its reads so far
    done: set[tuple] = field(default_factory=set)  # the reads made so far: (principal, action, target, path)

    @property
    def base_projects(self) -> set[int]:
        return {self.team, self.ops, *self.homes.values()}


def _team(db, users: dict[str, int], group_id: int, name: str) -> Project:
    """A team project with TEAM_PEOPLE and the group as members (founded by the instance's owner)."""
    project = Project(kind="team", owner_user_id=users["instance_owner"], name=name, name_key=fold(name),
                      color="#7db2ff", description="Books of TeamMarkQZ")
    db.add(project)
    db.flush()
    db.add_all([ProjectMember(project_id=project.id, user_id=users[person], role=role)
                for person, role in TEAM_PEOPLE])
    db.add(ProjectMember(project_id=project.id, group_id=group_id, role=GROUP_ROLE))
    db.flush()
    return project


def _people_and_projects(database) -> dict[str, Any]:
    with database.session() as db:
        users = {}
        for person, (name, role) in PEOPLE.items():
            override = "allow" if any(who.person == person and who.key for who in PRINCIPALS.values()) else None
            users[person] = User(email=email(person), name=name, instance_role=role, api_keys_override=override)
            db.add(users[person])
            db.flush()
            projects.ensure_personal_project(db, users[person])
        group = Group(name=GROUP, name_key=fold(GROUP), description="")
        db.add(group)
        db.flush()
        db.add(GroupMember(group_id=group.id, user_id=users["group_editor"].id))
        auditors = Group(name="Auditors", name_key=fold("Auditors"), description="")
        db.add(auditors)
        db.flush()
        team = _team(db, {person: user.id for person, user in users.items()}, group.id, "TeamMarkQZ")
        ops = Project(kind="team", owner_user_id=users["instance_owner"].id, name="OpsMarkQZ",
                      name_key=fold("OpsMarkQZ"), color="#5fd0ae", description="")
        db.add(ops)
        db.flush()
        db.add(ProjectMember(project_id=ops.id, user_id=users["stranger"].id, role="owner"))
        homes = {person: db.scalar(select(Project.id).where(Project.kind == "personal",
                                                            Project.owner_user_id == user.id))
                 for person, user in users.items()}
        return {"users": {person: user.id for person, user in users.items()}, "homes": homes, "team": team.id,
                "ops": ops.id, "group": group.id, "auditors": auditors.id, "personal": homes["personal_owner"]}


def _flows(database, ids: dict[str, Any]) -> dict[str, int]:
    """The one workflow of each project, its name, description and tag carrying the project's mark."""
    made = {}
    with database.session() as db:
        for target, project, author in ((TEAM, ids["team"], "instance_owner"), ("ops", ids["ops"], "instance_owner"),
                                        (PERSONAL, ids["personal"], "personal_owner")):
            actor = db.get(User, ids["users"][author])
            mark, tag = MARK_TEXTS[target]
            created = workflows.create(db, actor, name=f"{mark} flow", project_id=project)
            workflows.update(db, actor, created.id, name=f"{mark} flow", description=f"Notes of {mark}", tags=[tag])
            db.add(WorkflowMember(workflow_id=created.id, group_id=ids["auditors"], role="viewer"))
            if target != "ops":
                db.add_all([WorkflowMember(workflow_id=created.id, user_id=ids["users"][who], role=role)
                            for who, role in GRANTED])
            made[target] = created.id
        # The team's flow runs Ops' flow when it fails (an Action on failure, plan 17): Ops' name may
        # show in the editor's choices only to who sees Ops (the marks' check; review of plan 17, minor 8).
        on_error = {"engine_version": 1, "edges": [], "settings": {}, "nodes": [
            {"id": "e", "name": "On error", "type": "errorTrigger", "type_version": 1, "position": [0, 0],
             "params": {}, "credentials": {}, "settings": {}}]}
        handler = WorkflowVersion(workflow_id=made["ops"], number=2, definition=on_error,
                                  saved_by=ids["users"]["instance_owner"], saved_at=utcnow())
        db.add(handler)
        db.flush()
        db.get(Workflow, made["ops"]).production_version_id = handler.id
        chooser = {"run": "workflow", "workflow": made["ops"], "set_by": ids["users"]["instance_owner"]}
        team_version = db.scalar(select(WorkflowVersion).where(WorkflowVersion.workflow_id == made[TEAM]))
        team_version.definition = {**VALID_DEFINITION, "nodes": [{**VALID_DEFINITION["nodes"][0],
                                                                  "settings": {"on_failure": chooser}}]}
    return made


def _credentials(app, ids: dict[str, Any]) -> dict[str, int]:
    """A credential of the team's and of the personal project (plan 21: read as its project is)."""
    made = {}
    with app.state.database.session() as db:
        for target, project in ((TEAM, ids["team"]), (PERSONAL, ids["personal"])):
            credential = Credential(project_id=project, name=f"{target} credential", name_key=f"{target.lower()} credential",
                                    type="bearer", production_hosts="api.example.com", created_at=utcnow(),
                                    updated_at=utcnow())
            db.add(credential)
            db.flush()
            made[target] = credential.id
    return made


def _runs(app, flows: dict[str, int]) -> tuple[dict[str, int], dict[str, str]]:
    """A run of the team's and of the personal workflow with its step and a file (design of runs,
    B7: read like the workflow)."""
    made, files = {}, {}
    with app.state.database.session() as db:
        for target in (TEAM, PERSONAL):
            run = records.create(db, workflow=db.get(Workflow, flows[target]), environment="uat",
                                 trigger_type="manualTrigger", start_node_id="t", definition=VALID_DEFINITION,
                                 version_number=None, triggered_by=None)
            ref = app.state.files.put(db, io.BytesIO(RUN_FILE), execution_id=run.id, name="a.txt", mime="text/plain",
                                      max_bytes=100, run_left=100)
            records.add_step(db, run.id, {"position": 0, "node_id": "t", "node_name": "Manual trigger",
                                          "node_type": "manualTrigger", "status": "success", "started_at": utcnow(),
                                          "finished_at": utcnow(), "duration_ms": 0, "input": [], "input_count": 0,
                                          "input_shown": 0, "outputs": {"main": []}, "output_counts": {"main": 0},
                                          "outputs_shown": {"main": 0}, "error": None})
            made[target], files[target] = run.id, ref.id
    return made, files


def _sign_in(world: World) -> None:
    """A session for every person and a key for every key principal."""
    with world.database.session() as db:
        for person in SESSIONS:
            world.sessions[person] = web_sessions.create_session(
                db, db.get(User, world.users[person]), max_age=timedelta(hours=2))
        owner = db.get(User, world.users["instance_owner"])
        for name, who in PRINCIPALS.items():
            chosen = [{TEAM: world.team, PERSONAL: world.personal, "ops": world.ops}[who.limit]] if who.limit else []
            if who.key == "personal" and who.limit and who.person == "personal_owner":
                # A selection she could not make (TEAM is not hers to see): it is the database's, as if
                # she had lost the project after making the key; the key still reads nothing of it.
                key, world.tokens[name] = api_keys.create_personal(db, db.get(User, world.users[who.person]), name=name)
                key_selection.store(db, key, chosen, [])
            elif who.key == "personal":
                world.tokens[name] = api_keys.create_personal(db, db.get(User, world.users[who.person]), name=name,
                                                              project_ids=chosen)[1]
            elif who.key is not None:
                world.tokens[name] = api_keys.create_service(db, owner, name=name, scopes=[who.key],
                                                             project_ids=chosen)[1]
    for person in SESSIONS:
        page = send(world, person, Req("GET", "/account")).text
        world.csrf[person] = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def _database_url(postgres_name: str | None, folder) -> str:
    if postgres_name is None:
        return f"sqlite:///{folder / 'matrix.db'}"
    import psycopg

    with psycopg.connect(_pg_dsn(postgres_name), autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
    return f"postgresql+psycopg://{_pg_user()}@{_pg_host()}:5432/{postgres_name}"


@pytest.fixture(scope="module")
def world(_postgres_database, tmp_path_factory):
    """One prepared instance for the whole matrix (the per-test fixtures would build it ~1000 times)."""
    folder = tmp_path_factory.mktemp("matrix")
    with pytest.MonkeyPatch.context() as patch:  # as conftest's _isolated_environment, for the set-up
        patch.setenv("HOME", str(folder))
        for name in [name for name in os.environ if name.startswith("FLOWYARD_") and "_TEST_" not in name]:
            patch.delenv(name)
        # No workers: a run the matrix queues stays queued, so its cancel is the matrix's (design of runs, B5).
        settings = dataclasses.replace(load_settings({"FLOWYARD_DATA_DIR": str(folder / "data"),
                                                      "FLOWYARD_DATABASE_URL": _database_url(_postgres_database, folder),
                                                      "FLOWYARD_AUTO_MIGRATE": "1",
                                                      "FLOWYARD_ALLOWED_HOSTS": "testserver"}), workers=0)
        client = TestClient(create_app(settings), base_url="http://testserver", follow_redirects=False)
        client.__enter__()
        try:
            database = client.app.state.database
            ids = _people_and_projects(database)
            flows = _flows(database, ids)
            runs, run_files = _runs(client.app, flows)
            built = World(client=client, database=database, flows=flows, runs=runs, run_files=run_files,
                          credentials=_credentials(client.app, ids), **ids)
            _sign_in(built)
        except BaseException:
            client.__exit__(None, None, None)
            raise
    yield built
    client.__exit__(None, None, None)


# --- requests ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Req:
    method: str
    url: str
    form: dict[str, Any] | None = None  # a page's form (the session's CSRF token is added)
    json: dict[str, Any] | None = None  # an API write's body

    @property
    def api(self) -> bool:
        return self.url.startswith("/api/")


def send(world: World, principal: str, request: Req):
    """The request as `principal`: its session cookie, or its key in the header (never both). The
    cookie jar is emptied first, so no answer's cookie reaches another principal's request."""
    client, who = world.client, PRINCIPALS[principal]
    client.cookies.clear()
    if who.key is not None:
        headers = {"Authorization": f"Bearer {world.tokens[principal]}"}
    else:
        headers = {"Cookie": f"{SESSION_COOKIE}={world.sessions[principal]}"}
    if request.api and request.method != "GET":
        headers["X-Flowyard"] = "1"
    if request.json is not None:
        return client.request(request.method, request.url, json=request.json, headers=headers)
    if request.form is not None:
        data = dict(request.form)
        if who.key is None:
            data["csrf_token"] = world.csrf[principal]
        return client.request(request.method, request.url, data=data, headers=headers)
    return client.request(request.method, request.url, headers=headers)


@dataclass
class Scene:
    """What one row works on."""
    target: str | None  # TEAM, PERSONAL or None (the instance)
    project: int  # the project of the row
    workflow: int | None = None  # its workflow
    workflow_name: str = ""
    tag: str = ""  # the tag of that workflow
    member: int | None = None  # Vera's member row (of a copy of the team project)
    home: int = 0  # the actor's own personal project: a move out goes there, a move in comes from there
    incoming: int | None = None  # the actor's workflow that moves in
    name: str = ""  # a new name (with no mark in it)
    nora: int = 0  # whom an addition adds
    group: int = 0
    wmember: int | None = None  # a grant of the row's workflow (to Auditors), which wmrol and wm- change
    run: int | None = None  # a run of the row's workflow (queued, for run_cancel)
    run_file: str = ""  # a file of that run
    credential: int | None = None  # a credential of the row's project (plan 21)


def _get(url: str) -> Req:
    return Req("GET", url)


def _form(url: str, **values: Any) -> Req:
    return Req("POST", url, form={key: str(value) for key, value in values.items()})


def _api(method: str, url: str, body: dict[str, Any] | None = None) -> Req:
    return Req(method, url, json=body)


REQUESTS = {
    "overview": {"page": lambda s: _get("/?sort=name"), "fragment": lambda s: _get("/?fragment=list&sort=name"),
                 "api": lambda s: _get("/api/v1/workflows?sort=name")},
    "projects": {"page": lambda s: _get("/projects"), "api": lambda s: _get("/api/v1/projects?all=1")},
    "list": {"page": lambda s: _get(f"/?project={s.project}&sort=name"),
             "fragment": lambda s: _get(f"/?fragment=list&project={s.project}&sort=name"),
             "api": lambda s: _get(f"/api/v1/workflows?project={s.project}&sort=name")},
    "project": {"page": lambda s: _get(f"/projects/{s.project}"),
                "fragment": lambda s: _get(f"/projects/{s.project}?fragment=list"),
                "api": lambda s: _get(f"/api/v1/projects/{s.project}")},
    "workflow": {"page": lambda s: _get(f"/workflows/{s.workflow}"),
                 "api": lambda s: _get(f"/api/v1/workflows/{s.workflow}")},
    # The tag in another case, so the mark is not in the address (a page may write its address back).
    "tags": {"page": lambda s: _get(f"/?project={s.project}&tag={s.tag.upper()}"),
             "api": lambda s: _get(f"/api/v1/tags?project={s.project}")},
    "members": {"page": lambda s: _get(f"/projects/{s.project}"),
                "api": lambda s: _get(f"/api/v1/projects/{s.project}/members")},
    "new": {"page": lambda s: _form("/workflows", name=s.name, project_id=s.project),
            "api": lambda s: _api("POST", "/api/v1/workflows", {"name": s.name, "project_id": s.project})},
    "update": {"page": lambda s: _form(f"/workflows/{s.workflow}", name=s.name, description="", tags=""),
               "api": lambda s: _api("PATCH", f"/api/v1/workflows/{s.workflow}", {"name": s.name})},
    "duplicate": {"page": lambda s: _form(f"/workflows/{s.workflow}/duplicate"),
                  "api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/duplicate", {})},
    "move_out": {"page": lambda s: _form(f"/workflows/{s.workflow}/move", project_id=s.home),
                 "api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/move", {"project_id": s.home})},
    "move_in": {"page": lambda s: _form(f"/workflows/{s.incoming}/move", project_id=s.project),
                "api": lambda s: _api("POST", f"/api/v1/workflows/{s.incoming}/move", {"project_id": s.project})},
    "delete": {"page": lambda s: _form(f"/workflows/{s.workflow}/delete"),
               "api": lambda s: _api("DELETE", f"/api/v1/workflows/{s.workflow}")},
    "member_add": {"page": lambda s: _form(f"/projects/{s.project}/members", member=f"user-{s.nora}", role="viewer"),
                   "api": lambda s: _api("POST", f"/api/v1/projects/{s.project}/members",
                                         {"user_id": s.nora, "role": "viewer"})},
    "member_role": {"page": lambda s: _form(f"/projects/{s.project}/members/{s.member}", role="runner"),
                    "api": lambda s: _api("PATCH", f"/api/v1/projects/{s.project}/members/{s.member}",
                                          {"role": "runner"})},
    "member_remove": {"page": lambda s: _form(f"/projects/{s.project}/members/{s.member}/remove"),
                      "api": lambda s: _api("DELETE", f"/api/v1/projects/{s.project}/members/{s.member}")},
    "project_update": {"page": lambda s: _form(f"/projects/{s.project}", project_name=s.name, project_color="#5fd0ae",
                                               project_description=""),
                       "api": lambda s: _api("PATCH", f"/api/v1/projects/{s.project}", {"name": s.name})},
    "project_delete": {"page": lambda s: _form(f"/projects/{s.project}/delete"),
                       "api": lambda s: _api("DELETE", f"/api/v1/projects/{s.project}")},
    "users": {"api": lambda s: _get("/api/v1/users")},
    "groups": {"api": lambda s: _get("/api/v1/groups")},
    "group": {"api": lambda s: _get(f"/api/v1/groups/{s.group}")},
    "group_members": {"api": lambda s: _get(f"/api/v1/groups/{s.group}/members")},
    "project_create": {"page": lambda s: _form("/projects", project_name=s.name, project_color="#5fd0ae",
                                               project_description=""),
                       "api": lambda s: _api("POST", "/api/v1/projects", {"name": s.name})},
    "definition": {"page": lambda s: _get(f"/workflows/{s.workflow}/editor"),  # the editor's page
                   "api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/definition")},
    "version": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/versions/1")},
    "versions": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/versions")},  # plan 30
    "runs": {"page": lambda s: _get(f"/workflows/{s.workflow}?runs_environment=uat"),
             # with JavaScript the list is the editor's tab Runs (plan 17, Task 4)
             "fragment": lambda s: _get(f"/workflows/{s.workflow}/editor?runs=1"),
             "api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/runs")},
    "run": {"page": lambda s: _get(f"/workflows/{s.workflow}/runs/{s.run}"),
            # its other address, the editor's tab Runs (plan 16; the live part of the old page is gone)
            "fragment": lambda s: _get(f"/workflows/{s.workflow}/editor?run={s.run}"),
            "api": lambda s: _get(f"/api/v1/runs/{s.run}")},
    "run_step": {"api": lambda s: _get(f"/api/v1/runs/{s.run}/steps/t")},
    # the workflows the editor offers for an Action on failure (plan 17, Task 6)
    "failure_workflows": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/failure-workflows")},
    # a credential of the project (plan 21): read as its project is, never its values
    "credential": {"page": lambda s: _get(f"/credentials/{s.credential}"),
                   "api": lambda s: _get(f"/api/v1/credentials/{s.credential}")},
    # every credential one reads (plan 21): the row's is listed for one who sees its project
    "credentials": {"page": lambda s: _get("/credentials"), "api": lambda s: _get("/api/v1/credentials")},
    # the credentials the editor offers a step (plan 21): a session's, for one who sees the workflow
    "usable_credentials": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/credentials")},
    # the editor's window of a new credential (plan 25): whoever sees the workflow reads it; may_create says more
    "credential_form": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/credential-form?types=bearer")},
    # the workflows the editor offers for Run a workflow (plan 20, Task 7)
    "callable_workflows": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/callable-workflows")},
    # whether it listens for a call of a webhook's test address (plan 18)
    "test_webhook": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/test-webhook")},
    # what an expression gives in a run of the workflow (the editor's preview; plan 18): an editor's, as Save
    "preview": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/expression-preview",
                                      {"value": "{{ json }}", "run": s.run, "node": "t"})},
    "run_file": {"page": lambda s: _get(f"/workflows/{s.workflow}/runs/{s.run}/files/{s.run_file}"),
                 "api": lambda s: _get(f"/api/v1/runs/{s.run}/files/{s.run_file}")},
    # The page's Run starts the UAT version (write_scene gives the workflow one with a trigger).
    "run_start": {"page": lambda s: _form(f"/workflows/{s.workflow}/runs"),
                  "api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/runs", {"definition": VALID_DEFINITION})},
    "switch": {"page": lambda s: _form(f"/workflows/{s.workflow}/switches", uat="on"),
               "api": lambda s: _api("PATCH", f"/api/v1/workflows/{s.workflow}/switches", {"uat": True})},
    # Listen for a call of a webhook's test address, and stop (plan 18): as Run, a runner and up.
    "listen": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/test-webhook", {"node_id": "h", "definition": {
        **VALID_DEFINITION, "nodes": [{**VALID_DEFINITION["nodes"][0], "id": "h", "name": "Hook", "type": "webhookTrigger",
                                       "params": {"path": f"matrix/{s.workflow}", "method": "POST"}}]}})},
    "listen_stop": {"api": lambda s: _api("DELETE", f"/api/v1/workflows/{s.workflow}/test-webhook")},
    # The tokens of a Webhook step that requires one, and a new one (plan 28): an editor's, in a session only.
    "webhook_tokens": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/webhook-tokens/h")},
    "mail_looks": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/mail-looks/m")},  # 3. 12.
    "form_login": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/form-login/f")},  # plan 29
    "form_login_put": {"api": lambda s: _api("PUT", f"/api/v1/workflows/{s.workflow}/form-login/f",
                                              {"username": "orders", "password": "form-pass-word-1"})},
    "token_renew": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/webhook-tokens/h",
                                          {"environment": "uat"})},
    "token_ensure": {"api": lambda s: _api("PUT", f"/api/v1/workflows/{s.workflow}/webhook-tokens/h", {})},
    # A Jira: event step's webhook (plan 70): its states for whoever sees the workflow; one Flowyard could not remove
    # forgotten by an editor (review of plans 69-73). In a session only.
    "jira_hooks": {"api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/jira-hooks/j")},
    "jira_forget": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/jira-hooks/j/forget",
                                          {"environment": "uat"})},
    "run_cancel": {"page": lambda s: _form(f"/workflows/{s.workflow}/runs/{s.run}/cancel"),
                   "api": lambda s: _api("POST", f"/api/v1/runs/{s.run}/cancel", {})},
    "save_uat": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/save",
                                       {"target": "uat", "base_version": 1, "definition": VALID_DEFINITION})},
    "save_production": {"api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/save",
                                              {"target": "production", "base_version": 1,
                                               "definition": VALID_DEFINITION})},
    "wmembers": {"page": lambda s: _get(f"/workflows/{s.workflow}"),
                 "api": lambda s: _get(f"/api/v1/workflows/{s.workflow}/members")},
    "wmember_add": {"page": lambda s: _form(f"/workflows/{s.workflow}/members", member=f"user-{s.nora}", role="viewer"),
                    "api": lambda s: _api("POST", f"/api/v1/workflows/{s.workflow}/members",
                                          {"user_id": s.nora, "role": "viewer"})},
    "wmember_role": {"page": lambda s: _form(f"/workflows/{s.workflow}/members/{s.wmember}", role="runner"),
                     "api": lambda s: _api("PATCH", f"/api/v1/workflows/{s.workflow}/members/{s.wmember}",
                                           {"role": "runner"})},
    "wmember_remove": {"page": lambda s: _form(f"/workflows/{s.workflow}/members/{s.wmember}/remove"),
                       "api": lambda s: _api("DELETE", f"/api/v1/workflows/{s.workflow}/members/{s.wmember}")},
}


def _cases(actions: tuple[str, ...], targets: tuple[str | None, ...]) -> list[Any]:
    return [pytest.param(principal, action, target, path, id=f"{principal}-{action}-{target or 'instance'}-{path}")
            for principal in PRINCIPALS for action in actions for target in targets for path in REQUESTS[action]]


READ_CASES = _cases(READS, (TEAM, PERSONAL))
WRITE_CASES = _cases(WRITES, (TEAM, PERSONAL))
INSTANCE_READS = ("users", "groups", "group", "group_members")
INSTANCE_CASES = _cases(INSTANCE_ACTIONS, (None,))


# --- the answer ---------------------------------------------------------------------------------------

# (text, the principals who may see it): the projects' marks, and every person's e-mail, which only
# owners and admins of the instance see, and the person through their session (never through a
# key, R16).
MARKS = [(text, SEES[group]) for group, texts in MARK_TEXTS.items() for text in texts] + \
    [(email(person), frozenset({"instance_owner", "admin", person})) for person in PEOPLE]


def leaks(principal: str, text: str) -> list[str]:
    """The marks in `text` that `principal` may not see."""
    return [mark for mark, allowed in MARKS if principal not in allowed and mark in text]


def _ids(response) -> list[int]:
    return [item["id"] for item in response.json()["items"]]


def _names(response) -> list[str]:
    return [item["name"] for item in response.json()["items"]]


def _member_shown(name: str) -> str:
    return f'<span class="member-name">{html.escape(name)}</span>'


def shows(action: str, path: str, response, scene: Scene) -> bool:
    """Whether the answer of a read holds what the row is about."""
    text = response.text
    if action in ("overview", "list"):
        return scene.workflow in _ids(response) if path == "api" else f'href="/workflows/{scene.workflow}"' in text
    if action == "projects":
        return scene.project in _ids(response) if path == "api" else f'href="/projects/{scene.project}"' in text
    if action == "project":
        return response.json()["id"] == scene.project if path == "api" else \
            f'href="/workflows/{scene.workflow}"' in text  # its list of workflows
    if action == "workflow":
        return response.json()["id"] == scene.workflow if path == "api" else scene.workflow_name in text
    if action == "tags":
        return scene.tag in response.json()["items"] if path == "api" else \
            f'<option value="{scene.tag}" selected>' in text
    if action == "members":
        team = scene.target == TEAM
        if path == "api":
            return sorted(_names(response)) == (sorted([PEOPLE[p][0] for p, _role in TEAM_PEOPLE] + [GROUP])
                                                if team else [])
        names = [PEOPLE["viewer"][0], GROUP] if team else [PEOPLE["personal_owner"][0]]
        return all(_member_shown(name) in text for name in names)
    if action == "definition":
        if path == "page":  # built or not (tests run without a build): the name and the way back
            return scene.workflow_name in text and f'href="/workflows/{scene.workflow}"' in text
        return response.json()["version"] >= 1 and isinstance(response.json()["definition"], dict)
    if action == "version":
        return response.json()["version"] == 1
    if action == "versions":
        return [one["number"] for one in response.json()["versions"]][-1:] == [1]
    if action == "runs":
        if path == "fragment":  # the editor's tab Runs: the app lists the runs through the API (the api cell)
            return scene.workflow_name in text
        return scene.run in _ids(response) if path == "api" else f'/runs/{scene.run}"' in text
    if action == "run":
        if path == "fragment":  # the editor's page on the tab Runs: the app reads the run through the API (the api cell)
            return scene.workflow_name in text
        return response.json()["id"] == scene.run if path == "api" else 'id="step-t"' in text
    if action == "run_step":
        return response.json()["node_id"] == "t"
    if action == "preview":
        return response.json()["ran"] is True
    if action == "test_webhook":
        return set(response.json()) == {"listening", "expires_at", "execution_id"}
    if action == "credential":
        return response.json()["id"] == scene.credential if path == "api" else f"{scene.target or TEAM} credential" in text
    if action == "credentials":
        return scene.credential in _ids(response) if path == "api" else f'href="/credentials/{scene.credential}"' in text
    if action == "usable_credentials":
        return set(response.json()) == {"choices"}
    if action == "webhook_tokens":
        return set(response.json()) == {"tokens"}
    if action == "mail_looks":
        return set(response.json()) == {"looks"}
    if action == "jira_hooks":
        return set(response.json()) == {"production", "uat"}
    if action == "form_login":
        return set(response.json()) == {"username", "password_set"}
    if action == "credential_form":
        return set(response.json()) == {"may_create", "reason", "project", "workflow", "kinds", "stores", "store_default",
                                        "store_default_name", "store_chosen"}  # the owner, 7. 12.
    if action == "callable_workflows":
        return set(response.json()) == {"choices"}
    if action == "failure_workflows":  # its choices and what was chosen: the team's flow runs Ops' flow
        answer = response.json()
        return set(answer) == {"choices", "chosen"} and len(answer["chosen"]) == (1 if scene.target == TEAM else 0)
    if action == "run_file":
        return response.content == RUN_FILE
    if action == "wmembers":
        granted = sorted([PEOPLE[who][0] for who, _role in GRANTED] + ["Auditors"])
        return sorted(_names(response)) == granted if path == "api" else _member_shown("Auditors") in text
    if action == "users":
        return PEOPLE["non_member"][0] in _names(response)
    if action == "groups":
        return GROUP in _names(response)
    if action == "group":
        return response.json()["name"] == GROUP
    if action == "group_members":
        return _names(response) == [PEOPLE["group_editor"][0]]
    raise AssertionError(f"no read {action}")


def _sentence(principal: str, action: str) -> str:
    """The sentence of a 403: apart from any project, the action's; for somebody granted a workflow
    alone, who sees neither its project nor its owners, the workflow's (review of plan 08, M3)."""
    if action in INSTANCE_SENTENCES:
        return INSTANCE_SENTENCES[action]
    if principal in dict(GRANTED):
        return COPY_NEEDS_THE_PROJECT if action == "duplicate" else WORKFLOW_ROLE_TOO_LOW
    return ROLE_TOO_LOW


def check_answer(response, cell: str, request: Req, action: str, principal: str = "") -> None:
    status, label = response.status_code, f"{request.method} {request.url} -> {response.status_code}"
    if cell in ("200", "hide"):
        if request.method == "GET":
            assert status == 200, label
        elif not request.api:
            assert status == 303 and not response.headers["location"].startswith("/login"), label
        else:
            assert status == API_SUCCESS.get(action, 200), label
    elif cell == "403":
        sentence = _sentence(principal, action)
        assert status == 403, label
        if request.api:
            assert response.json() == {"error": "forbidden", "message": sentence}, label
        else:
            assert sentence in html.unescape(response.text), label
    elif cell == "404":
        assert status == 404, label
        assert not request.api or response.json() == {"error": "not_found"}, label
    elif cell == "422":
        assert status == 422, label
        assert not request.api or response.json()["error"] == "invalid", label
    elif cell == "key":
        assert status == 403, label
        assert (request.method == "GET" and not request.api) or response.json() == SESSION_REQUIRED, label
    elif cell == "scope":
        assert (status, response.json()) == (403, {"error": "forbidden", "missing_scope": SCOPES[action]}), label
    else:
        raise AssertionError(f"unknown cell {cell!r}")


# --- the scenes ---------------------------------------------------------------------------------------

def home_of(world: World, principal: str) -> int:
    """The personal project of the person behind the principal (a service key: the instance owner's,
    which it cannot touch anyway)."""
    return world.homes[PRINCIPALS[principal].person or "instance_owner"]


def read_scene(world: World, target: str | None) -> Scene:
    shown = target or TEAM
    project = world.team if shown == TEAM else world.personal
    return Scene(target=target, project=project, workflow=world.flows[shown],
                 workflow_name=f"{MARK_TEXTS[shown][0]} flow", tag=MARK_TEXTS[shown][1], group=world.group,
                 nora=world.users["non_member"], run=world.runs.get(shown), run_file=world.run_files.get(shown, ""),
                 credential=world.credentials.get(shown))


_counter = itertools.count(1)


def _victim(db, world: World, project_id: int, name: str) -> int:
    owner = db.get(User, world.users["instance_owner"])
    return workflows.create(db, owner, name=name, project_id=project_id).id


def write_scene(world: World, principal: str, action: str, target: str | None) -> Scene:
    """Fresh things for a write: a copy of the team project (with its members and, unless the
    project is to be deleted, a workflow), or a new workflow in the personal project."""
    n = next(_counter)
    scene = Scene(target=target, project=world.personal, home=home_of(world, principal), name=f"Matrix {action} {n}",
                  nora=world.users["non_member"], group=world.group)
    if target is None:
        return scene
    with world.database.session() as db:
        if target == TEAM or action in ("member_role", "member_remove"):
            # On the personal project these name a member of another project: not one of its own.
            copy = _team(db, world.users, world.group, f"TeamMarkQZ {n}")
            scene.member = db.scalar(select(ProjectMember.id).where(ProjectMember.project_id == copy.id,
                                                                    ProjectMember.user_id == world.users["viewer"]))
            if target == TEAM:
                scene.project = copy.id
        mark = MARK_TEXTS[target][0]
        if action != "project_delete":
            scene.workflow_name = f"{mark} victim {n}"
            scene.workflow = _victim(db, world, scene.project, scene.workflow_name)
            db.add_all([WorkflowMember(workflow_id=scene.workflow, user_id=world.users[who], role=role)
                        for who, role in GRANTED])
        if action == "move_in":
            scene.incoming = _victim(db, world, scene.home, f"Matrix incoming {n}")
        if action == "run_start":
            version = WorkflowVersion(workflow_id=scene.workflow, number=2, definition=VALID_DEFINITION)
            db.add(version)
            db.flush()
            db.get(Workflow, scene.workflow).uat_version_id = version.id
        if action == "listen":  # one who may not edit listens with the UAT version (plan 21): its Webhook
            hooked = {**VALID_DEFINITION, "nodes": [{**VALID_DEFINITION["nodes"][0], "id": "h", "name": "Hook",
                                                     "type": "webhookTrigger",
                                                     "params": {"path": f"matrix/{scene.workflow}", "method": "POST"}}]}
            version = WorkflowVersion(workflow_id=scene.workflow, number=2, definition=hooked)
            db.add(version)
            db.flush()
            db.get(Workflow, scene.workflow).uat_version_id = version.id
        if action == "listen_stop":
            db.add(WebhookTest(workflow_id=scene.workflow, node_id="h", path=f"matrix/{scene.workflow}", method="POST",
                               definition=VALID_DEFINITION, user_id=world.users["instance_owner"],
                               expires_at=utcnow() + timedelta(minutes=2)))
        if action == "run_cancel":
            scene.run = records.create(db, workflow=db.get(Workflow, scene.workflow), environment="uat",
                                       trigger_type="manualTrigger", start_node_id="t", definition=VALID_DEFINITION,
                                       version_number=None, triggered_by=None).id
        if action == "jira_forget":  # a webhook Flowyard could not remove from Jira
            db.add(JiraWebhook(workflow_id=scene.workflow, node_id="j", environment="uat", state="removing",
                               fingerprint="matrix", jira_id="7"))
        if action in ("wmember_role", "wmember_remove"):
            grant = WorkflowMember(workflow_id=scene.workflow, group_id=world.auditors, role="viewer")
            db.add(grant)
            db.flush()
            scene.wmember = grant.id
    return scene


def outcome(db, action: str, scene: Scene) -> bool:
    """Whether the write's change is there."""
    workflow = db.get(Workflow, scene.workflow) if scene.workflow else None
    if action == "new":
        return db.scalar(select(func.count()).where(Workflow.project_id == scene.project,
                                                    Workflow.name == scene.name)) == 1
    if action == "update":
        return workflow.name == scene.name
    if action == "duplicate":
        return db.scalar(select(func.count()).where(Workflow.project_id == scene.project, Workflow.id != scene.workflow,
                                                    Workflow.name.contains(scene.workflow_name))) == 1
    if action == "move_out":
        return workflow.project_id == scene.home
    if action == "move_in":
        return db.get(Workflow, scene.incoming).project_id == scene.project
    if action == "delete":  # into the trash (design of the trash, T2)
        return workflow is not None and workflow.deleted_at is not None
    if action == "member_add":
        return db.scalar(select(exists().where(ProjectMember.project_id == scene.project,
                                               ProjectMember.user_id == scene.nora)))
    if action == "member_role":
        return db.get(ProjectMember, scene.member).role == "runner"
    if action == "member_remove":
        return db.get(ProjectMember, scene.member) is None
    if action == "project_update":
        return db.get(Project, scene.project).name == scene.name
    if action == "project_delete":  # into the trash (T3)
        return db.get(Project, scene.project).deleted_at is not None
    if action == "project_create":
        return db.scalar(select(exists().where(Project.name == scene.name)))
    if action == "save_uat":
        return workflow.uat_version is not None and workflow.uat_version.number == 2
    if action == "save_production":
        return workflow.production_version_id is not None
    if action == "run_start":
        return db.scalar(select(exists().where(Execution.workflow_id == scene.workflow)))
    if action == "switch":
        return workflow.uat_active
    if action == "listen":
        return db.scalar(select(exists().where(WebhookTest.workflow_id == scene.workflow)))
    if action == "listen_stop":
        return not db.scalar(select(exists().where(WebhookTest.workflow_id == scene.workflow)))
    if action == "run_cancel":
        return db.get(Execution, scene.run).status == "canceled"
    if action == "wmember_add":
        return db.scalar(select(exists().where(WorkflowMember.workflow_id == scene.workflow,
                                               WorkflowMember.user_id == scene.nora)))
    if action == "wmember_role":
        return db.get(WorkflowMember, scene.wmember).role == "runner"
    if action == "wmember_remove":
        return db.get(WorkflowMember, scene.wmember) is None
    if action == "token_ensure":  # the step's two tokens made (review of plan 28, I4)
        return set(db.scalars(select(WebhookToken.environment).where(WebhookToken.workflow_id == scene.workflow))) == \
            {"production", "uat"}
    if action == "token_renew":  # a token made for the step's UAT (plan 28)
        return db.scalar(select(WebhookToken.environment).where(WebhookToken.workflow_id == scene.workflow)) == "uat"
    if action == "jira_forget":  # the webhook forgotten
        return not db.scalar(select(exists().where(JiraWebhook.workflow_id == scene.workflow)))
    if action == "form_login_put":  # the step's name and password set (plan 29)
        return db.scalar(select(FormLogin.username).where(FormLogin.workflow_id == scene.workflow)) == "orders"
    raise AssertionError(f"no write {action}")


def state(world: World, scene: Scene) -> tuple:
    """Everything a write of the row could change."""
    with world.database.session() as db:
        flows = sorted(db.execute(select(Workflow.id, Workflow.name, Workflow.project_id).where(
            Workflow.project_id.in_([scene.project, scene.home]) | Workflow.id.in_(
                [scene.workflow or 0, scene.incoming or 0]))).all())
        members = sorted(db.execute(select(ProjectMember.id, ProjectMember.user_id, ProjectMember.group_id,
                                           ProjectMember.role).where(
            (ProjectMember.project_id == scene.project) | (ProjectMember.id == (scene.member or 0)))).all())
        project = db.execute(select(Project.name, Project.color, Project.description).where(
            Project.id == scene.project)).all()
        named = db.scalar(select(func.count()).where(Project.name == scene.name))
        granted = sorted(db.execute(select(WorkflowMember.id, WorkflowMember.user_id, WorkflowMember.group_id,
                                           WorkflowMember.role).where(
            WorkflowMember.workflow_id == (scene.workflow or 0))).all())
        saved = db.execute(select(Workflow.uat_version_id, Workflow.production_version_id,
                                  select(func.count()).select_from(WorkflowVersion)
                                  .where(WorkflowVersion.workflow_id == Workflow.id).scalar_subquery())
                           .where(Workflow.id == (scene.workflow or 0))).all()
        hooks = db.scalar(select(func.count()).select_from(JiraWebhook).where(
            JiraWebhook.workflow_id == (scene.workflow or 0)))
        return flows, members, project, named, granted, saved, hooks, db.scalar(select(func.max(AuditEvent.id)))


def reset(world: World) -> None:
    """Delete what a write made and put the personal project back as it was, so no row depends on
    another (every workflow and project but the world's own goes)."""
    with world.database.session() as db:
        db.execute(delete(Workflow).where(Workflow.id.not_in(list(world.flows.values()))))
        db.execute(delete(Tag).where(~exists().where(WorkflowTag.tag_id == Tag.id)))
        db.execute(delete(ProjectMember).where(ProjectMember.project_id.in_(list(world.homes.values()))))
        db.execute(delete(Project).where(Project.id.not_in(list(world.base_projects))))
        db.execute(update(Project).where(Project.id.in_(list(world.homes.values())))
                   .values(name="", name_key="", color="#a39fad", description=""))


# --- the matrix ---------------------------------------------------------------------------------------

# A form of a page (its action) -> the action of the table it does; a link -> the read it opens.
FORMS = {("workflows", ""): "update", ("workflows", "/duplicate"): "duplicate", ("workflows", "/move"): "move_out",
         ("workflows", "/delete"): "delete", ("projects", ""): "project_update",
         ("projects", "/delete"): "project_delete", ("projects", "/members"): "member_add",
         ("projects", "/members/#"): "member_role", ("projects", "/members/#/remove"): "member_remove",
         ("workflows", "/members"): "wmember_add", ("workflows", "/members/#"): "wmember_role",
         ("workflows", "/members/#/remove"): "wmember_remove", ("workflows", "/runs"): "run_start",
         ("workflows", "/runs/#/cancel"): "run_cancel", ("workflows", "/switches"): "switch",
         # The dialog Variables (plan 36): its forms are offered as New workflow is, to an editor and up (the maker of
         # a variable too, whom the matrix's world has none of: tests/test_project_variable_pages.py)
         ("projects", "/variables"): "new", ("projects", "/variables/#"): "new",
         ("projects", "/variables/#/delete"): "new"}
# Only the forms that change something (a filter is a GET form to the page itself), and the menu
# items of a list, which point a shared dialog's form at their row (data-dialog-action).
CHANGES = (re.compile(r'<form(?=[^>]*\smethod="post")[^>]*\saction="/(workflows|projects)/(\d+)((?:/[a-z]+|/\d+)*)"'),
           re.compile(r'\sdata-dialog-action="/(workflows|projects)/(\d+)((?:/[a-z]+|/\d+)*)"'))
LINK = re.compile(r'href="/(workflows|projects)/(\d+)["?#]')


def not_allowed_on_page(world: World, principal: str, text: str) -> list[str]:
    """The forms of a page that the principal's role in the world's projects does not allow, and
    the links to their projects and workflows it cannot open (R5: what the role does not allow is
    not offered)."""
    targets = {("workflows", world.flows[TEAM]): TEAM, ("workflows", world.flows[PERSONAL]): PERSONAL,
               ("projects", world.team): TEAM, ("projects", world.personal): PERSONAL}
    found = []
    for kind, number, rest in (match for pattern in CHANGES for match in pattern.findall(text)):
        target = targets.get((kind, int(number)))
        action = FORMS[(kind, re.sub(r"/\d+", "/#", rest))]
        if target and expected(principal, action, target, "page") != "200":
            found.append(f"form /{kind}/{number}{rest}")
    for kind, number in LINK.findall(text):
        target = targets.get((kind, int(number)))
        if target and expected(principal, "workflow" if kind == "workflows" else "project", target, "page") != "200":
            found.append(f"link /{kind}/{number}")
    return sorted(set(found))


def run_read(world: World, principal: str, action: str, target: str | None, path: str):
    """A read, its answer checked against the table and kept for the check of the check."""
    scene = read_scene(world, target)
    request = REQUESTS[action][path](scene)
    response = send(world, principal, request)
    cell = expected(principal, action, target, path)
    check_answer(response, cell, request, action, principal)
    if cell in ("200", "hide"):
        assert shows(action, path, response, scene) is (cell == "200"), \
            f"{request.url}: {'shows nothing of it' if cell == '200' else 'shows what it should not'}"
    if not request.api:
        assert not_allowed_on_page(world, principal, response.text) == [], request.url
    world.seen.setdefault(principal, []).append(response.text)
    world.done.add((principal, action, target, path))
    return response


@pytest.mark.parametrize(("principal", "action", "target", "path"), READ_CASES)
def test_a_read(world, principal, action, target, path):
    response = run_read(world, principal, action, target, path)
    assert leaks(principal, response.text) == []


@pytest.mark.parametrize(("principal", "action", "target", "path"), WRITE_CASES + INSTANCE_CASES)
def test_a_write_or_the_directory(world, principal, action, target, path):
    if action in INSTANCE_READS:
        response = run_read(world, principal, action, None, path)
        assert leaks(principal, response.text) == []
        return
    cell = expected(principal, action, target, path)
    try:
        scene = write_scene(world, principal, action, target)
        before = state(world, scene)
        request = REQUESTS[action][path](scene)
        response = send(world, principal, request)
        check_answer(response, cell, request, action, principal)
        assert leaks(principal, response.text) == []
        if cell == "200":
            with world.database.session() as db:
                assert outcome(db, action, scene), f"{request.method} {request.url} answered but changed nothing"
        else:
            assert state(world, scene) == before, f"{request.method} {request.url} was refused but changed something"
    finally:
        reset(world)


# --- the check of the check -------------------------------------------------------------------------

@pytest.mark.parametrize("principal", list(PRINCIPALS))
def test_everything_a_principal_may_see_shows_in_its_reads(world, principal):
    """Otherwise a mark would watch nothing: with everything one may see, the marks are there (the
    reads the matrix made already, and those it did not, say under -k, made now)."""
    for case in READ_CASES + INSTANCE_CASES:
        who, action, target, path = case.values
        if who == principal and action in READS + INSTANCE_READS and case.values not in world.done:
            run_read(world, principal, action, target, path)
    texts = world.seen[principal]
    missing = [mark for mark, allowed in MARKS if principal in allowed and not any(mark in t for t in texts)]
    assert missing == []


def test_a_form_or_link_the_role_does_not_allow_is_caught(world):
    """not_allowed_on_page() reads the forms, menu items and links of a real page: those an editor
    gets on the team project's page are not a viewer's, those of its owner (Move, Delete, the
    project's settings) not an editor's, and its link is no outsider's."""
    page = send(world, "editor", Req("GET", f"/projects/{world.team}")).text
    assert not_allowed_on_page(world, "editor", page) == []
    team_flow = world.flows[TEAM]
    assert f"form /workflows/{team_flow}/duplicate" in set(not_allowed_on_page(world, "viewer", page))
    assert f"link /workflows/{team_flow}" in not_allowed_on_page(world, "non_member", page)
    # ?members=1: the dialog Members with its form New member (drawn on that address only)
    owner_page = send(world, "project_owner", Req("GET", f"/projects/{world.team}?members=1")).text
    assert {f"form /projects/{world.team}", f"form /projects/{world.team}/members",
            f"form /workflows/{team_flow}/delete", f"form /workflows/{team_flow}/move"} <= \
        set(not_allowed_on_page(world, "editor", owner_page))


def test_a_mark_in_an_answer_is_caught(world):
    """leaks() finds a mark in a real answer of somebody who may see it, for everybody who may not."""
    text = send(world, "instance_owner", Req("GET", "/api/v1/users")).text
    assert leaks("non_member", text) == [email(person) for person in PEOPLE if person != "non_member"]
    text = send(world, "instance_owner", Req("GET", f"/workflows/{world.flows[PERSONAL]}")).text
    assert {"PersonalMarkQZ", "tagpersonalqz"} <= set(leaks("service_all", text))


# --- the table and the routes -------------------------------------------------------------------------

def test_the_tables_have_a_cell_for_every_principal_and_action():
    known = {"200", "hide", "403", "404", "422", "key", "scope"}
    assert set(TABLE) == set(PRINCIPALS) == set(INSTANCE_TABLE)
    for principal, rows in TABLE.items():
        assert [len(row.split()) for row in rows] == [len(ACTIONS)] * 2, principal
        assert {cell for row in rows for cell in row.split()} <= known, principal
        assert len(INSTANCE_TABLE[principal].split()) == len(INSTANCE_ACTIONS), principal


def test_the_table_agrees_with_who_sees_what():
    """A principal reads a workflow of a project exactly when it may see the project's marks."""
    for principal in PRINCIPALS:
        for target in (TEAM, PERSONAL):
            assert (expected(principal, "workflow", target, "api") == "200") is (principal in SEES[target]), \
                (principal, target)


def test_the_table_lets_no_key_write_and_refuses_no_session_as_a_key():
    for principal, who in PRINCIPALS.items():
        for target in (TEAM, PERSONAL):
            cells = TABLE[principal][0 if target == TEAM else 1].split()
            if who.key is not None:
                assert {cells[ACTIONS.index(action)] for action in WRITES + ("members",)} == {"key"}, principal
            else:
                assert "key" not in cells and "scope" not in cells, principal


def _route_of(app, request: Req) -> str:
    path = request.url.split("?")[0]
    for route in flat_routes(app):
        methods = getattr(route, "methods", None)
        if methods and request.method in methods and route.matches({"type": "http", "path": path,
                                                                     "method": request.method})[0] == Match.FULL:
            return f"{request.method} {route.path}"
    raise AssertionError(f"no route for {request.method} {path}")


def test_the_matrix_asks_every_route_of_projects_workflows_members_and_the_directory(world):
    app = world.client.app
    scene = Scene(target=TEAM, project=1, workflow=1, member=1, home=1, incoming=1, nora=1, group=1, name="x",
                  tag="x", wmember=1, run=1, run_file="f")
    asked = {_route_of(app, build(scene)) for paths in REQUESTS.values() for build in paths.values()}
    areas = ("/projects", "/workflows", "/api/v1/projects", "/api/v1/workflows", "/api/v1/tags", "/api/v1/users",
             "/api/v1/groups", "/api/v1/runs")
    every = {f"{method} {route.path}" for route in flat_routes(app) if route.path.startswith(areas) or route.path == "/"
             for method in (getattr(route, "methods", None) or ())}
    # Instance management (accounts, groups) is for owners and admins only: test_api_users_groups.
    managed = {name for name in every if name.startswith(("POST /api/v1/users", "PATCH /api/v1/users",
                                                          "DELETE /api/v1/users", "POST /api/v1/groups",
                                                          "PATCH /api/v1/groups", "DELETE /api/v1/groups"))}
    # One's own newest run of the editor (plan 26): no principal of the matrix has one; who gets what is
    # tests/test_debug_runs.py::test_editor_run_is_the_person_s_newest_of_the_editor.
    own = {"GET /api/v1/workflows/{workflow_id}/editor-run"}
    # Approval's answer in the editor and its people (plan 35: tests/test_approval_pages.py), the project's variables
    # (plan 36: tests/test_project_variable_pages.py, tests/test_variable_steps.py) hold their own rights.
    elsewhere = {"POST /api/v1/runs/{run_id}/approval", "GET /api/v1/workflows/{workflow_id}/approvers",
                 "GET /api/v1/workflows/{workflow_id}/variables", "POST /projects/{project_id}/variables",
                 "POST /projects/{project_id}/variables/{variable_id}",
                 "POST /projects/{project_id}/variables/{variable_id}/delete",
                 # the pins kept with the workflow (plan 53): tests/test_pins_kept.py (a reader reads, an editor pins;
                 # the last run that gave a step's output, plan 75: an editor's, never another's run to a step)
                 "GET /api/v1/workflows/{workflow_id}/pins", "PUT /api/v1/workflows/{workflow_id}/pins/{node_id}",
                 "DELETE /api/v1/workflows/{workflow_id}/pins/{node_id}",
                 "GET /api/v1/workflows/{workflow_id}/pins/{node_id}/last-run",
                 # the check as it is built (plan 57) and the export and import (plan 58): their own tests
                 # (tests/test_unfinished_steps.py, tests/test_workflow_export_pages.py)
                 "POST /api/v1/workflows/{workflow_id}/check", "GET /api/v1/workflows/{workflow_id}/export",
                 "POST /api/v1/workflows/import", "GET /workflows/{workflow_id}/export", "POST /workflows/import",
                 # the chosen steps as a file (plan 78): tests/test_steps_file.py (a reader of the workflow only)
                 "POST /api/v1/workflows/{workflow_id}/steps-file",
                 # a person's own draft of a workflow (the owner, 7. 12.): tests/test_workflow_drafts.py
                 "GET /api/v1/workflows/{workflow_id}/draft", "PUT /api/v1/workflows/{workflow_id}/draft",
                 "DELETE /api/v1/workflows/{workflow_id}/draft"}
    assert every - managed - own - elsewhere - asked == set()
    # Insights refuse nobody signed in (nor a key with insights:read): each gets the numbers of what
    # they see - tests/test_insights.py and test_insights_page.py hold who sees which numbers.
    assert set(key_routes(app)) - {"GET /api/v1/openapi.json", "GET /api/v1/insights"} <= asked


def test_the_sentences_are_those_of_the_app():
    """The 403 answers say the sentences of roles and groups (kept here as text, as a reader sees them)."""
    assert ROLE_TOO_LOW == roles.ROLE_TOO_LOW and MEMBERS_HIDDEN == groups.MEMBERS_HIDDEN
    assert WORKFLOW_ROLE_TOO_LOW == roles.WORKFLOW_ROLE_TOO_LOW
    assert COPY_NEEDS_THE_PROJECT == roles.COPY_NEEDS_THE_PROJECT
