# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Jira: event (plan 70; the owner, 8. 12.: Jira's events in one step with its settings). A kind of webhook:
its path is held as a Webhook's, Jira calls /webhook/<path>?token=<the step's token> (the token is the step's,
outside the definition, as a Webhook's: Jira sends no header of ours); Jira Cloud also signs its calls with a secret of
the registration's own (X-Hub-Signature), checked when it is there and wanted once one came. Flowyard registers the
webhook in Jira itself when the credential may (runs/jira_hooks.py); else its window shows what to set up by hand. Run
by hand in the editor, it gives a sample."""
from __future__ import annotations

from typing import Any

from ...i18n_keys import N_
from ..base import NodeType
from ..values import as_dict

# Jira's events (Atlassian's webhook documentation), by what they are about
EVENTS = {
    "jira:issue_created": N_("Issue created"), "jira:issue_updated": N_("Issue updated"),
    "jira:issue_deleted": N_("Issue deleted"),
    "comment_created": N_("Comment created"), "comment_updated": N_("Comment updated"),
    "comment_deleted": N_("Comment deleted"),
    "issuelink_created": N_("Issue link created"), "issuelink_deleted": N_("Issue link deleted"),
    "worklog_created": N_("Worklog created"), "worklog_updated": N_("Worklog updated"),
    "worklog_deleted": N_("Worklog deleted"),
    "project_created": N_("Project created"), "project_updated": N_("Project updated"),
    "project_deleted": N_("Project deleted"),
    "jira:version_created": N_("Version created"), "jira:version_updated": N_("Version updated"),
    "jira:version_released": N_("Version released"), "jira:version_unreleased": N_("Version unreleased"),
    "jira:version_moved": N_("Version moved"), "jira:version_deleted": N_("Version deleted"),
    "sprint_created": N_("Sprint created"), "sprint_started": N_("Sprint started"),
    "sprint_closed": N_("Sprint closed"),
    "sprint_updated": N_("Sprint updated"), "sprint_deleted": N_("Sprint deleted"),
    "board_created": N_("Board created"), "board_updated": N_("Board updated"), "board_deleted": N_("Board deleted"),
    "board_configuration_changed": N_("Board configuration changed"),
    "user_created": N_("User created"), "user_updated": N_("User updated"), "user_deleted": N_("User deleted"),
    "option_voting_changed": N_("Setting changed: voting"), "option_watching_changed": N_("Setting changed: watching"),
    "option_unassigned_issues_changed": N_("Setting changed: unassigned issues"),
    "option_subtasks_changed": N_("Setting changed: subtasks"),
    "option_attachments_changed": N_("Setting changed: attachments"),
    "option_issuelinks_changed": N_("Setting changed: issue links"),
    "option_timetracking_changed": N_("Setting changed: time tracking"),
}

# The events by what they are about, for the editor's picker (plan 73; the owner, 8. 12.: a list to search and tick)
GROUPS = (
    (N_("Issues"), ("jira:issue_created", "jira:issue_updated", "jira:issue_deleted")),
    (N_("Comments"), ("comment_created", "comment_updated", "comment_deleted")),
    (N_("Issue links"), ("issuelink_created", "issuelink_deleted")),
    (N_("Worklogs"), ("worklog_created", "worklog_updated", "worklog_deleted")),
    (N_("Projects"), ("project_created", "project_updated", "project_deleted")),
    (N_("Versions"), ("jira:version_created", "jira:version_updated", "jira:version_released",
                      "jira:version_unreleased", "jira:version_moved", "jira:version_deleted")),
    (N_("Sprints"), ("sprint_created", "sprint_started", "sprint_closed", "sprint_updated", "sprint_deleted")),
    (N_("Boards"), ("board_created", "board_updated", "board_deleted", "board_configuration_changed")),
    (N_("Users"), ("user_created", "user_updated", "user_deleted")),
    (N_("Jira's settings"), tuple(event for event in EVENTS if event.startswith("option_"))),
)


class JiraEvent(NodeType):
    type = "jiraTrigger"
    section = "jira"
    label = N_("Jira: event")
    description = N_("Starts the workflow when something happens in Jira: an issue, a comment, a sprint, a version…")
    group = "trigger"
    inputs = ()
    credential_slots = [{"name": "jira", "label": N_("Jira, to register the webhook"),
                         "types": ["jira_cloud", "jira_dc"], "optional": True}]
    params = [
        {"name": "events", "label": N_("Events"), "kind": "choices", "choices": list(EVENTS), "choice_labels": EVENTS,
         "choice_groups": GROUPS, "default": "jira:issue_created, jira:issue_updated"},
        {"name": "jql", "label": N_("Only issues of this JQL"), "kind": "text", "default": "",
         "hint": N_("Such as project = ACME; for the events of issues, comments, worklogs and links. Empty: all.")},
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True,
         "hint": N_("The end of the address Jira calls, such as jira-acme.")},
    ]

    @classmethod
    def sample_items(cls, node: dict[str, Any]) -> list[dict[str, Any]]:
        """A run by hand: an event as Jira sends one, made up."""
        event = str((node.get("params") or {}).get("events") or "").split(",")[0].strip() or "jira:issue_created"
        issue = {"id": "10001", "key": "ACME-1", "fields": {"summary": "A sample issue", "status": {"name": "To Do"}}}
        return [{"json": {"event": event, "issue_key": issue["key"], "webhookEvent": event, "timestamp": 0,
                          "issue": issue}}]


def item_of(body: Any) -> dict[str, Any]:
    """The item of Jira's call: its event's name and the issue's key on top of what Jira sent."""
    sent = body if isinstance(body, dict) else {"body": body}
    return {"json": {"event": sent.get("webhookEvent"), "issue_key": as_dict(sent.get("issue")).get("key"), **sent}}


STEPS = (JiraEvent,)
