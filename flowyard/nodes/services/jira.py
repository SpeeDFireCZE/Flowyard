# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step Jira (plan 70; the owner, 8. 12.: one step with its settings, the API's addresses known): *What* (an
issue, a comment, an attachment, a user), then its *Operation*; the fields of that operation only. It works with a
Jira Cloud or a Jira Data Center credential alike (jira_api.py chooses the API). A search gives an item for each issue
and a list an item for each entry; a download puts the attachment among the item's files."""
from __future__ import annotations

from typing import Any

from ... import strict_json
from ...engine import StepFailed
from ...engine.numbers import number
from ...i18n_keys import N_
from ..base import CALL_SECONDS, NodeType, StepContext
from ..values import text
from .jira_api import JiraApi

WHAT = {"issue": N_("Issue"), "comment": N_("Comment"), "attachment": N_("Attachment"), "user": N_("User")}
OPERATIONS = {
    "issue": {"create": N_("Create"), "get": N_("Get"), "search": N_("Search by JQL"), "update": N_("Update"),
              "delete": N_("Delete"), "change_status": N_("Change its status"), "changelog": N_("Get its changelog"),
              "notify": N_("Send a notification")},
    "comment": {"add": N_("Add"), "get": N_("Get"), "get_all": N_("Get all of an issue"), "update": N_("Update"),
                "delete": N_("Delete")},
    "attachment": {"add": N_("Add a file of the item"), "download": N_("Download"),
                   "list": N_("List those of an issue"), "remove": N_("Remove")},
    "user": {"create": N_("Create"), "get": N_("Get"), "delete": N_("Delete")},
}
RECIPIENTS = {"reporter": N_("The reporter"), "assignee": N_("The assignee"), "watchers": N_("The watchers"),
              "voters": N_("The voters")}
NO_KEY = N_("Give the issue's key, such as ACME-12.")
NO_VALUE = N_("Fill in {field_label}.")  # the field's label, in the reader's language
NO_OBJECT = N_("“{name_label}” takes a JSON object.")
UNKNOWN_OPERATION = N_("Choose an operation.")


def _when(what: str, *operations: str) -> dict[str, list[str]]:
    return {"what": [what], f"{what}_operation": list(operations)}


ISSUE_KEYED = ("get", "update", "delete", "change_status", "changelog", "notify")
KEYED = [_when("issue", *ISSUE_KEYED), {"what": ["comment"]}, _when("attachment", "add", "list")]


class Jira(NodeType):
    type = "jira"
    section = "jira"
    label = N_("Jira")
    description = N_("Creates, finds and changes issues, comments, attachments and users in Jira Cloud or Data Center.")
    group = "action"
    credential_slots = [{"name": "jira", "label": N_("Jira"), "types": ["jira_cloud", "jira_dc"]}]
    params = [
        {"name": "what", "label": N_("What"), "kind": "choice", "choices": list(WHAT), "choice_labels": WHAT,
         "default": "issue"},
        *[{"name": f"{what}_operation", "label": N_("Operation"), "kind": "choice", "choices": list(labels),
           "choice_labels": labels, "default": next(iter(labels)), "shown_when": {"what": [what]}}
          for what, labels in OPERATIONS.items()],
        {"name": "key", "label": N_("Issue key"), "kind": "text", "default": "", "shown_when": KEYED,
         "hint": N_("Such as ACME-12, or an expression such as {{ json.issue_key }}.")},
        # issues: create and update
        {"name": "project", "load": {}, "label": N_("Project key"), "kind": "text", "default": "",
         "shown_when": _when("issue", "create"), "hint": N_("Such as ACME.")},
        {"name": "issue_type", "load": {}, "label": N_("Issue type"), "kind": "text", "default": "Task",
         "shown_when": _when("issue", "create"), "hint": N_("As Jira names it, such as Task, Bug or Story.")},
        {"name": "summary", "label": N_("Summary"), "kind": "text", "default": "",
         "shown_when": _when("issue", "create", "update")},
        {"name": "description", "label": N_("Description"), "kind": "text", "default": "", "lines": 5,
         "shown_when": _when("issue", "create", "update"), "hint": N_("Plain text; a blank line starts a paragraph.")},
        {"name": "priority", "load": {}, "label": N_("Priority"), "kind": "text", "default": "",
         "shown_when": _when("issue", "create", "update"),
         "hint": N_("As Jira names it, such as High; empty: Jira's own.")},
        {"name": "labels", "label": N_("Labels"), "kind": "text", "default": "",
         "shown_when": _when("issue", "create", "update"), "hint": N_("Separated by commas.")},
        {"name": "assignee", "label": N_("Assignee"), "kind": "text", "default": "",
         "shown_when": _when("issue", "create", "update"),
         "hint": N_("Cloud: the person's account ID; Data Center: the user name. Empty: unchanged.")},
        {"name": "more_fields", "label": N_("More fields (JSON)"), "kind": "json", "default": None,
         "shown_when": _when("issue", "create", "update"),
         "hint": N_("Any other fields as Jira names them, such as {\"customfield_10010\": \"x\"}.")},
        # issues: search
        {"name": "jql", "label": N_("JQL"), "kind": "text", "default": "", "holds": "jql", "shown_when": _when("issue", "search"),
         "hint": N_("Such as project = ACME AND status = \"To Do\".")},
        {"name": "fields", "label": N_("Fields"), "kind": "text", "default": "",
         "shown_when": _when("issue", "search", "get"), "hint": N_("Separated by commas; empty: Jira's usual ones.")},
        # at most 50 unless all are asked (review of plans 69-73: a broad JQL pulled every issue into memory)
        {"name": "return_all", "label": N_("All the issues it finds"), "kind": "switch", "default": False,
         "shown_when": _when("issue", "search")},
        {"name": "limit", "label": N_("At most"), "kind": "number", "within": (1, 10**9), "whole": True, "default": 50,
         "shown_when": {**_when("issue", "search"), "return_all": [False]}},
        {"name": "delete_subtasks", "label": N_("Delete its subtasks too"), "kind": "switch", "default": False,
         "shown_when": _when("issue", "delete")},
        {"name": "status", "load": {}, "label": N_("New status"), "kind": "text", "default": "",
         "shown_when": _when("issue", "change_status"), "hint": N_("Its name as Jira shows it, such as In Progress.")},
        # issues: notify
        {"name": "subject", "label": N_("Subject"), "kind": "text", "default": "",
         "shown_when": _when("issue", "notify")},
        {"name": "to", "label": N_("To"), "kind": "choices", "choices": list(RECIPIENTS), "choice_labels": RECIPIENTS,
         "default": "watchers", "shown_when": _when("issue", "notify")},
        # comments, and the text of a notification
        {"name": "comment_id", "label": N_("Comment ID"), "kind": "text", "default": "",
         "shown_when": _when("comment", "get", "update", "delete")},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "lines": 4,
         "shown_when": [_when("comment", "add", "update"), _when("issue", "notify")]},
        # attachments
        {"name": "file", "from_input": "file", "label": N_("File of the item"), "kind": "text", "default": "data",
         "shown_when": _when("attachment", "add")},
        {"name": "attachment_id", "label": N_("Attachment ID"), "kind": "text", "default": "",
         "shown_when": _when("attachment", "download", "remove")},
        {"name": "into", "label": N_("Name of the file in the item"), "kind": "text", "default": "data",
         "shown_when": _when("attachment", "download")},
        # users
        {"name": "email", "label": N_("Email"), "kind": "text", "default": "", "shown_when": _when("user", "create")},
        {"name": "name", "label": N_("User name"), "kind": "text", "default": "",
         "shown_when": _when("user", "create"), "hint": N_("Data Center only; Cloud invites by the email.")},
        {"name": "user", "label": N_("User"), "kind": "text", "default": "",
         "shown_when": _when("user", "get", "delete"),
         "hint": N_("Cloud: the account ID; Data Center: the user name.")},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 30},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        what = ctx.param("what", index)
        operation = ctx.param(f"{what}_operation", index) if what in OPERATIONS else None
        if operation not in OPERATIONS.get(what, {}):
            raise StepFailed(UNKNOWN_OPERATION)
        timeout = ctx.param("timeout_seconds", index)
        api = JiraApi(ctx.credential("jira"), seconds=lambda: ctx.seconds(timeout), allowed=ctx.run.allowed_hosts,
                      save_file=ctx.save, stopped=ctx.over, look=ctx.look)
        found = HANDLERS[what](api, operation, _Params(ctx, index), item, ctx)
        return {"main": [made if "json" in made else {"json": made} for made in found]}


# A missing value is named by its field's label, put into the reader's language (NO_VALUE)
LABELS = {param["name"]: param["label"] for param in Jira.params}


class _Params:
    """The step's values for one item, text trimmed; a required one missing fails in words."""

    def __init__(self, ctx: StepContext, index: int) -> None:
        self.ctx, self.index = ctx, index

    def raw(self, name: str) -> Any:
        return self.ctx.param(name, self.index)

    def text(self, name: str) -> str:
        return text(self.raw(name)).strip()

    def listed(self, name: str) -> list[str]:
        """The values of a list an expression gave ({{ json.fields.labels }}), or of a text separated by commas: each trimmed,
        the empty ones left out."""
        given = self.raw(name)
        parts = map(text, given) if isinstance(given, list) else text(given).split(",")
        return [one.strip() for one in parts if one.strip()]

    def written(self, name: str) -> Any:
        """A text, or a document of Jira's as it is (another issue's description); None when there is nothing."""
        given = self.raw(name)
        return given if isinstance(given, dict) and given else self.text(name) or None

    def needed(self, name: str) -> str:
        value = self.text(name)
        if not value:
            if name == "key":
                raise StepFailed(NO_KEY)
            raise StepFailed(NO_VALUE, field_label=LABELS[name])
        return value


def _more_fields(given: _Params) -> dict[str, Any]:
    """More fields: an object, or its text (an expression's); an issue made without them, and no word, is no help."""
    more = given.raw("more_fields")
    if isinstance(more, str) and more.strip():
        try:
            more = strict_json.loads(more)
        except ValueError:
            raise StepFailed(NO_OBJECT, name_label=LABELS["more_fields"]) from None
    if more not in (None, "") and not isinstance(more, dict):
        raise StepFailed(NO_OBJECT, name_label=LABELS["more_fields"])
    return more or {}


def _issue_fields(given: _Params, *, creating: bool, cloud: bool) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if creating:
        fields["project"] = {"key": given.needed("project")}
        fields["issuetype"] = {"name": given.text("issue_type") or "Task"}
        fields["summary"] = given.needed("summary")
    elif given.text("summary"):
        fields["summary"] = given.text("summary")
    if (description := given.written("description")) is not None:
        fields["description"] = description
    if given.text("priority"):
        fields["priority"] = {"name": given.text("priority")}
    if labels := given.listed("labels"):  # only commas change nothing: [] would clear the issue's labels (review of plan 70)
        fields["labels"] = labels
    if assignee := given.text("assignee"):  # Cloud knows a person by the account ID, Data Center by the user name
        fields["assignee"] = {"accountId": assignee} if cloud else {"name": assignee}
    return {**fields, **_more_fields(given)}


def _most(given: _Params) -> int:
    """How many issues a search gives; for none, or one below 1 written there (many write 0 for "no limit"), the usual 50."""
    most = number(given.raw("limit"))
    return 50 if most is None or most < 1 else int(most)


def _issue(api: JiraApi, operation: str, given: _Params, _item: dict[str, Any], _ctx: Any) -> list[Any]:
    if operation == "create":
        return [api.create_issue(_issue_fields(given, creating=True, cloud=api.cloud))]
    if operation == "search":
        return api.search(given.text("jql"), given.listed("fields") or None, None if given.raw("return_all") else _most(given))
    key = given.needed("key")
    if operation == "get":
        return [api.get_issue(key, given.listed("fields") or None)]
    if operation == "update":
        return [api.update_issue(key, _issue_fields(given, creating=False, cloud=api.cloud))]
    if operation == "delete":
        return [api.delete_issue(key, given.raw("delete_subtasks") is True)]
    if operation == "change_status":
        return [api.change_status(key, given.needed("status"))]
    if operation == "changelog":
        return api.changelog(key)
    chosen = set(given.listed("to"))  # notify
    return [api.notify(key, given.needed("subject"), given.text("text"),
                       {who: True for who in RECIPIENTS if who in chosen})]


def _comment_text(given: _Params) -> Any:
    return given.written("text") or given.needed("text")


def _comment(api: JiraApi, operation: str, given: _Params, _item: dict[str, Any], _ctx: Any) -> list[Any]:
    key = given.needed("key")
    if operation == "add":
        return [api.add_comment(key, _comment_text(given))]
    if operation == "get_all":
        return api.comments(key)
    comment = given.needed("comment_id")
    if operation == "get":
        return [api.get_comment(key, comment)]
    if operation == "update":
        return [api.update_comment(key, comment, _comment_text(given))]
    return [api.delete_comment(key, comment)]


def _attachment(api: JiraApi, operation: str, given: _Params, item: dict[str, Any], ctx: Any) -> list[Any]:
    if operation == "add":
        ref, opened = ctx.open(item, given.text("file") or "data")
        with opened:
            return api.add_attachment(given.needed("key"), ref.name, opened, ref.mime)
    if operation == "list":
        return api.attachments(given.needed("key"))
    attachment = given.needed("attachment_id")
    if operation == "remove":
        return [api.remove_attachment(attachment)]
    meta, file = api.download(attachment)
    return [{"json": meta, "binary": {**(item.get("binary") or {}), given.text("into") or "data": file}}]


def _user(api: JiraApi, operation: str, given: _Params, _item: dict[str, Any], _ctx: Any) -> list[Any]:
    if operation == "create":
        # no password in the step (readable by every reader of it): Jira makes one, the person sets theirs (review)
        return [api.create_user(given.needed("email"), given.text("name"))]
    who = given.needed("user")
    return [api.get_user(who) if operation == "get" else api.delete_user(who)]


HANDLERS = {"issue": _issue, "comment": _comment, "attachment": _attachment, "user": _user}
STEPS = (Jira,)
