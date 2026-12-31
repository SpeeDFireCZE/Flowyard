# SPDX-License-Identifier: AGPL-3.0-or-later
"""n8n's nodes of services and its other starts (plan 89) as Flowyard's: files of a server, Discord, Jira, another workflow; a
mailbox, a chat and Jira's events. The format is the export's; nothing of n8n's code or texts."""
from __future__ import annotations

from typing import Any

from ..i18n_keys import N_
from ..nodes.services.jira_trigger import EVENTS
from ..nodes.values import as_dict, as_list
from .expressions import by_expression
from .made import Made, Mapper, Said, chosen, item_file, rows_of
from .steps import FILES
from .texts import quoted

CHOOSE_WEBHOOK = N_("From n8n: here a message goes through a channel's webhook: make one in Discord and choose its "
                    "credential.")
WEBHOOK_OF = N_("From n8n: here a message goes through a channel's webhook: make one in Discord for “{channel}” and "
                "choose its credential.")
CHOOSE_WORKFLOW = N_("From n8n: it ran the workflow “{name}”: choose it here.")


def _label(given: Any) -> str:
    """What was chosen in a list there, as the list named it."""
    return str(as_dict(given).get("cachedResultName") or chosen(given) or "")


# --- files, messages ----------------------------------------------------------------------------------------------------

def _ftp(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    operation, binary = p.get("operation", "download"), p.get("binaryPropertyName") or "data"
    if operation not in ("download", "upload", "list", "rename", "delete"):
        return None
    if operation == "upload" and p.get("binaryData", True) is False:  # a text typed there; here a file of the item
        return None
    path = said.text(p.get("oldPath" if operation == "rename" else "path", ""), "path")
    made = Made("ftp", {"operation": operation, "path": path}, adds=None if operation == "list" else ())
    if operation == "rename":
        made.params["new_path"] = said.text(p.get("newPath", ""), "new_path")
    elif operation == "download":
        into = made.params["into"] = said.text(binary, "into")
        made.files = {into: into}
    elif operation == "upload":
        item_file(made, "file", binary, said)
    elif operation == "list":  # the whole way to a file, which here is put together; a file is "-" there, a folder "d"
        made.names = {"modifyTime": "modified", "type": '="d" if {item}.type == "folder" else "-"',
                      "path": None if "{{" in path else f"={quoted(path.rstrip('/') + '/')} ~ {{item}}.name",
                      **dict.fromkeys(("accessTime", "rights", "owner", "group"))}
    said.rest(as_dict(p.get("options")), (), "options.")
    return made


def _discord(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("resource", "message") != "message" or p.get("operation", "send") not in ("send", "sendLegacy"):
        return None
    options = as_dict(p.get("options"))
    made = Made("discordSend", {"text": said.text(p.get("content", p.get("text", "")), "text")}, adds=("discord",), more=True,
                names={"id": "discord.message_id", **dict.fromkeys(("channel_id", "content", "author", "timestamp"))})
    if options.get("username"):
        made.params["username"] = said.text(options["username"], "username")
    if p.get("webhookUri") or p.get("authentication", "botToken") != "webhook":  # the address holds its token: never here
        if channel := _label(p.get("channelId")):
            said.say(WEBHOOK_OF, channel=channel)
        else:
            said.say(CHOOSE_WEBHOOK)
    said.rest(options, ("username",), "options.")
    return made


def _other_workflow(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    if p.get("source", "database") != "database":
        return None
    said.say(CHOOSE_WORKFLOW, name=_label(p.get("workflowId")))
    return Made("runWorkflow", {"workflow": None, "send": "each" if p.get("mode") == "each" else "all",
                                "wait": as_dict(p.get("options")).get("waitForSubWorkflow", True) is not False})


# --- Jira ---------------------------------------------------------------------------------------------------------------

# n8n's fields of an issue whose value is an object of Jira's, by what it is known by
OBJECTS = {"priority": ("priority", "id"), "parentIssueKey": ("parent", "key"), "reporter": ("reporter", "id")}


def _issue_fields(given: dict[str, Any], setting: str, said: Said) -> dict[str, Any]:
    """An issue's fields, those Flowyard has no field for as Jira names them; `setting`: where they stand in the node."""
    made: dict[str, Any] = {name: said.text(given[name], name) for name in ("summary", "description") if given.get(name)}
    more: dict[str, Any] = {}
    if labels := given.get("labels"):
        made["labels"] = ", ".join(map(str, labels)) if isinstance(labels, list) else said.text(labels, "labels")
    if person := chosen(given.get("assignee")):
        made["assignee"] = said.text(person, "assignee")
    for theirs, (name, known) in OBJECTS.items():
        if value := chosen(given.get(theirs)):
            more[name] = {known: said.rewritten(value, "more_fields")}
    for row in rows_of(given, "customFieldsUi", "customFieldsValues"):
        if field := chosen(row.get("fieldId")):
            more[str(field)] = said.rewritten(row.get("fieldValue"), "more_fields")
    if status := given.get("statusId"):  # by its number there, by its name here, in a step of its own
        said.dropped.append(f"statusId: {_label(status)}")
    said.rest(given, ("summary", "description", "labels", "assignee", "customFieldsUi", "statusId", "issueType", *OBJECTS),
              f"{setting}.")
    if more:
        made["more_fields"] = more
    return made


def _new_issue(p: dict[str, Any], said: Said) -> dict[str, Any] | None:
    project, kind = chosen(p.get("project")), chosen(p.get("issueType"))
    if not project:
        return None
    made = _issue_fields({**as_dict(p.get("additionalFields")), "summary": p.get("summary")}, "additionalFields", said)
    # chosen in a list there: known by their numbers, not by a key and a name
    ids = {name: {"id": str(value)} for name, value in (("project", project), ("issuetype", kind))
           if str(value or "").isdigit()}
    more = {**ids, **made.get("more_fields", {})}
    if more:
        made["more_fields"] = more
    return {"issue_operation": "create", "project": said.text(project, "project"),
            "issue_type": _label(p.get("issueType")) or "Task", **made}


def _found_issues(p: dict[str, Any], said: Said) -> dict[str, Any]:
    options = as_dict(p.get("options"))
    said.rest(options, ("jql", "fields", "expand"), "options.")
    made: dict[str, Any] = {"issue_operation": "search", "jql": said.text(options.get("jql", ""), "jql")}
    if options.get("fields"):
        made["fields"] = said.text(options["fields"], "fields")
    if p.get("returnAll"):
        made["return_all"] = True
    else:
        made["limit"] = said.number(p.get("limit"), 1, 10**6, 50, "limit", "limit")
    return made


def _issue(p: dict[str, Any], operation: str, said: Said) -> dict[str, Any] | None:
    if operation == "create":
        return _new_issue(p, said)
    if operation == "getAll":
        return _found_issues(p, said)
    more = as_dict(p.get("additionalFields"))
    made: dict[str, Any] = {"issue_operation": operation, "key": said.text(p.get("issueKey", ""), "key")}
    if operation == "get":
        said.rest(more, ("fields", "expand", "properties", "updateHistory"), "additionalFields.")
        if more.get("fields"):
            made["fields"] = said.text(more["fields"], "fields")
    elif operation == "update":
        made |= _issue_fields(as_dict(p.get("updateFields")), "updateFields", said)
    elif operation == "delete":
        if p.get("deleteSubtasks"):
            made["delete_subtasks"] = True
    elif operation == "notify":
        said.rest(more, ("subject", "textBody"), "additionalFields.")
        made["subject"] = said.text(more.get("subject", ""), "subject")
        made["text"] = said.text(more.get("textBody", ""), "text")
    elif operation != "changelog":  # which needs the key alone
        return None
    return made


COMMENTS = {"add": "add", "get": "get", "getAll": "get_all", "update": "update", "remove": "delete"}


def _comment(p: dict[str, Any], operation: str, said: Said) -> dict[str, Any] | None:
    if operation not in COMMENTS:
        return None
    made = {"comment_operation": COMMENTS[operation], "key": said.text(p.get("issueKey", ""), "key")}
    said.rest(as_dict(p.get("options")), ("expand",), "options.")
    if operation in ("get", "update", "remove"):
        made["comment_id"] = said.text(p.get("commentId", ""), "comment_id")
    if operation in ("add", "update"):
        made["text"] = said.text(p.get("comment", ""), "text")
    return made


def _attachment(p: dict[str, Any], operation: str, said: Said) -> dict[str, Any] | None:
    if operation == "add":
        return {"attachment_operation": "add", "key": said.text(p.get("issueKey", ""), "key"),
                "file": said.text(p.get("binaryPropertyName") or "data", "file")}
    if operation == "getAll" and not p.get("download"):
        return {"attachment_operation": "list", "key": said.text(p.get("issueKey", ""), "key")}
    one = {"attachment_id": said.text(p.get("attachmentId", ""), "attachment_id")}
    if operation == "remove":
        return {"attachment_operation": "remove", **one}
    if operation == "get" and p.get("download"):
        return {"attachment_operation": "download", **one, "into": said.text(p.get("binaryProperty") or "data", "into")}
    return None


def _user(p: dict[str, Any], operation: str, said: Said) -> dict[str, Any] | None:
    if operation == "create":
        return {"user_operation": "create", "email": said.text(p.get("emailAddress", ""), "email"),
                "name": said.text(p.get("username", ""), "name")}
    if operation in ("get", "delete"):
        return {"user_operation": operation, "user": said.text(p.get("accountId", ""), "user")}
    return None


JIRA = {"issue": ("issue", _issue), "issueComment": ("comment", _comment), "issueAttachment": ("attachment", _attachment),
        "user": ("user", _user)}


def _jira(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    what, mapper = JIRA.get(p.get("resource", "issue"), (None, None))
    params = mapper(p, p.get("operation", "create"), said) if mapper else None
    if params is None:
        return None
    made = Made("jira", {"what": what, **params})
    if params.get("attachment_operation") == "add":
        made.file_params["file"] = params["file"]
    return made


# --- the starts ---------------------------------------------------------------------------------------------------------

# how n8n names what a mail holds, in its simple form and in the one it takes apart; as it came (raw) nothing here has it
MAIL = {
    "simple": {"textPlain": "text", "textHtml": "html", "messageId": "message_id", "from": "from.address", "to": "to.0.address",
               "cc": "cc.0.address", "metadata": None, "attributes": None},
    "resolved": {"textAsHtml": "html", "messageId": "message_id", "from.text": "from.address", "from.value.0": "from", "headers": None,
                 **{f"{who}.text": f"{who}.0.address" for who in ("to", "cc")}, **{f"{who}.value": who for who in ("to", "cc")}}}


def _mailbox(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    options, prefix = as_dict(p.get("options")), str(p.get("dataPropertyAttachmentsPrefixName") or "attachment_")
    form = p.get("format", "simple")
    if form not in MAIL:
        return None
    known = ("forceReconnect", "allowUnauthorizedCerts", "trackLastMessageId")
    if options.get("customEmailConfig") == '["UNSEEN"]':  # which mails: the new ones, as here
        known += ("customEmailConfig",)
    said.rest(options, known, "options.")
    return Made("emailTrigger", {"folder": said.text(p.get("mailbox") or "INBOX", "folder"), "every": 1,
                                 "attachments": p.get("downloadAttachments") is True or form == "resolved",
                                 "after": "leave" if p.get("postProcessAction") == "nothing" else "read"}, inputs=(),
                names=MAIL[form], files={f"{prefix}{number}": f"attachment_{number + 1}" for number in range(FILES)})  # there from 0


def _chat(p: dict[str, Any], _v: float, said: Said) -> Made | None:
    """A chat's messages. One kept to some people or some chats is never open to others: when nobody can tell to whom, it is no
    start."""
    more = as_dict(p.get("additionalFields"))
    people, chats = (str(more.get(name) or "") for name in ("userIds", "chatIds"))
    if by_expression(people) or any(one.strip() and not one.replace(",", " ").strip() for one in (people, chats)):
        return None
    others = [str(one) for one in as_list(p.get("updates")) if one not in ("message", "channel_post")]
    if others:
        said.dropped.append(f"updates: {', '.join(others)}")
    said.rest(more, ("chatIds", "userIds"), "additionalFields.")
    made = Made("telegramTrigger", {"chats": said.text(chats, "chats")}, inputs=(), within="telegram")
    if people.strip():  # here a step of its own lets their messages through
        made.then = Made("filter", {"conditions": [{"left": "{{ json.message.from.id }}", "operator": "equals", "right": one.strip()}
                                                   for one in people.split(",") if one.strip()], "combine": "any"}, adds=())
    return made


def _jira_event(p: dict[str, Any], _v: float, said: Said) -> Made:
    more, asked = as_dict(p.get("additionalFields")), [str(one) for one in as_list(p.get("events"))]
    unknown = [one for one in asked if one != "*" and one not in EVENTS]
    if unknown:
        said.dropped.append(f"events: {', '.join(unknown)}")
    said.rest(more, ("filter",), "additionalFields.")
    events = list(EVENTS) if "*" in asked else [one for one in EVENTS if one in asked]
    return Made("jiraTrigger", {"events": ", ".join(events), "jql": said.text(more.get("filter", ""), "jql"),
                                "path": "jira"}, inputs=())


MAPPERS: dict[str, Mapper] = {
    "ftp": _ftp, "discord": _discord, "executeWorkflow": _other_workflow, "jira": _jira,
    "emailReadImap": _mailbox, "telegramTrigger": _chat, "jiraTrigger": _jira_event}
