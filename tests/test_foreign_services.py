# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 89, task 4: n8n's nodes of services and its other starts as Flowyard's, and what the step behind reads of them."""
from __future__ import annotations

import pytest

from flowyard import foreign
from tests.test_foreign_import import _file, _links, _node
from tests.test_foreign_steps import one


def _chosen(value, name=None):
    return {"__rl": True, "mode": "list", "value": value, **({"cachedResultName": name} if name else {})}


@pytest.mark.parametrize(("given", "made"), [
    ({"path": "/in/a.csv"}, {"operation": "download", "path": "/in/a.csv", "into": "data"}),
    ({"protocol": "sftp", "operation": "download", "path": "=/in/{{ $json.name }}", "binaryPropertyName": "doc"}, {"operation": "download", "path": "/in/{{ json.name }}", "into": "doc"}),
    ({"operation": "upload", "path": "/out/a.csv", "binaryPropertyName": "doc"}, {"operation": "upload", "path": "/out/a.csv", "file": "doc"}),
    ({"operation": "list", "path": "/in"}, {"operation": "list", "path": "/in"}),
    ({"operation": "rename", "oldPath": "/a", "newPath": "/b", "options": {}}, {"operation": "rename", "path": "/a", "new_path": "/b"}),
    ({"operation": "delete", "path": "/a", "options": {}}, {"operation": "delete", "path": "/a"})])
def test_files_of_a_server(given, made):
    found, notes, _said = one("ftp", given)
    assert found == ("ftp", made) and not notes


def test_a_listing_a_file_of_a_call_and_a_text_for_a_file():
    assert one("ftp", {"operation": "list", "path": "/"}, reads="={{ $json.modifyTime }} {{ $json.name }}")[2] == "{{ json.modified }} {{ json.name }}"
    # the file of an answer is "file" here
    found = [_node("Call", "httpRequest", {"url": "https://a.example.com/", "options": {"response": {"response": {"responseFormat": "file"}}}}, 4.2),
             _node("Put", "ftp", {"operation": "upload", "path": "/a"})]
    assert foreign.convert(_file(found, _links(("Call", "Put"))))[1]["nodes"][1]["params"]["file"] == "file"
    assert one("ftp", {"operation": "upload", "path": "/a", "binaryData": False, "fileContent": "x"})[0][0] == "code"
    assert "options.recursive" in one("ftp", {"operation": "delete", "path": "/a", "options": {"folder": True, "recursive": True}})[1]


def test_a_message_to_discord_never_brings_its_address():
    made, notes, _said = one("discord", {"authentication": "webhook", "content": "={{ $json.text }}", "options": {"username": "Shop"}}, 2)
    assert made == ("discordSend", {"text": "{{ json.text }}", "username": "Shop"}) and not notes
    made, notes, _said = one("discord", {"guildId": _chosen("1"), "channelId": _chosen("22", "orders"), "content": "x", "options": {}}, 2)
    assert made == ("discordSend", {"text": "x"}) and "orders" in notes and "webhook" in notes
    address = "https://discord.com/api/webhooks/1/token-of-a-test"
    made, notes, _said = one("discord", {"webhookUri": address, "text": "x", "options": {}})
    assert made == ("discordSend", {"text": "x"}) and "token-of-a-test" not in notes and "webhook" in notes
    made, notes, _said = one("discord", {"webhookUri": address, "resource": "channel", "operation": "create"}, 2)
    assert made[0] == "code" and "token-of-a-test" not in notes


def test_graphql():
    made, notes, said = one("graphql", {"endpoint": "https://api.example.com/graphql", "query": "{ me { id } }", "variables": "={\"a\": {{ $json.a }} }", "requestFormat": "json"},
                            reads="={{ $json.data.me.id }}")
    assert made == ("graphql", {"url": "https://api.example.com/graphql", "query": "{ me { id } }", "variables": {"a": "{{ json.a|fromjson }}"}})
    assert said == "{{ json.graphql.data.me.id }}" and not notes
    assert "headerParametersUi" in one("graphql", {"endpoint": "https://a.example.com", "query": "x", "headerParametersUi": {"parameter": [{"name": "a", "value": "b"}]}})[1]


@pytest.mark.parametrize(("given", "made", "said"), [
    ({"project": _chosen("10000", "Acme"), "issueType": _chosen("10001", "Bug"), "summary": "={{ $json.title }}",
      "additionalFields": {"description": "x", "labels": ["a", "b"], "assignee": _chosen("acc-1"), "priority": _chosen("3"), "parentIssueKey": "ACME-1",
                           "customFieldsUi": {"customFieldsValues": [{"fieldId": _chosen("customfield_10010"), "fieldValue": "z"}]}}},
     {"what": "issue", "issue_operation": "create", "project": "10000", "issue_type": "Bug", "summary": "{{ json.title }}", "description": "x", "labels": "a, b",
      "assignee": "acc-1", "more_fields": {"project": {"id": "10000"}, "issuetype": {"id": "10001"}, "priority": {"id": "3"}, "parent": {"key": "ACME-1"}, "customfield_10010": "z"}}, ""),
    ({"operation": "get", "issueKey": "={{ $json.key }}", "additionalFields": {"fields": "summary"}}, {"what": "issue", "issue_operation": "get", "key": "{{ json.key }}", "fields": "summary"}, ""),
    ({"operation": "getAll", "options": {"jql": "project = ACME"}}, {"what": "issue", "issue_operation": "search", "jql": "project = ACME", "limit": 50}, ""),
    ({"operation": "getAll", "returnAll": True, "options": {}}, {"what": "issue", "issue_operation": "search", "jql": "", "return_all": True}, ""),
    ({"operation": "update", "issueKey": "ACME-2", "updateFields": {"summary": "y", "statusId": _chosen("31", "Done")}},
     {"what": "issue", "issue_operation": "update", "key": "ACME-2", "summary": "y"}, "Done"),
    ({"operation": "delete", "issueKey": "ACME-2", "deleteSubtasks": True}, {"what": "issue", "issue_operation": "delete", "key": "ACME-2", "delete_subtasks": True}, ""),
    ({"operation": "changelog", "issueKey": "ACME-2"}, {"what": "issue", "issue_operation": "changelog", "key": "ACME-2"}, ""),
    ({"operation": "notify", "issueKey": "ACME-2", "additionalFields": {"subject": "s", "textBody": "t"}}, {"what": "issue", "issue_operation": "notify", "key": "ACME-2", "subject": "s", "text": "t"}, ""),
    ({"resource": "issueComment", "operation": "add", "issueKey": "ACME-2", "comment": "hello"}, {"what": "comment", "comment_operation": "add", "key": "ACME-2", "text": "hello"}, ""),
    ({"resource": "issueComment", "operation": "update", "issueKey": "ACME-2", "commentId": "5", "comment": "x"},
     {"what": "comment", "comment_operation": "update", "key": "ACME-2", "comment_id": "5", "text": "x"}, ""),
    ({"resource": "issueComment", "operation": "getAll", "issueKey": "ACME-2"}, {"what": "comment", "comment_operation": "get_all", "key": "ACME-2"}, ""),
    ({"resource": "issueAttachment", "operation": "add", "issueKey": "ACME-2"}, {"what": "attachment", "attachment_operation": "add", "key": "ACME-2", "file": "data"}, ""),
    ({"resource": "issueAttachment", "operation": "get", "attachmentId": "9", "download": True, "binaryProperty": "doc"},
     {"what": "attachment", "attachment_operation": "download", "attachment_id": "9", "into": "doc"}, ""),
    ({"resource": "issueAttachment", "operation": "getAll", "issueKey": "ACME-2"}, {"what": "attachment", "attachment_operation": "list", "key": "ACME-2"}, ""),
    ({"resource": "issueAttachment", "operation": "remove", "attachmentId": "9"}, {"what": "attachment", "attachment_operation": "remove", "attachment_id": "9"}, ""),
    ({"resource": "user", "operation": "create", "username": "ada", "emailAddress": "ada@example.com", "displayName": "Ada"},
     {"what": "user", "user_operation": "create", "email": "ada@example.com", "name": "ada"}, "displayName"),
    ({"resource": "user", "operation": "get", "accountId": "acc-1"}, {"what": "user", "user_operation": "get", "user": "acc-1"}, "")])
def test_jira(given, made, said):
    found, notes, _read = one("jira", given)
    assert found == ("jira", made) and (said in notes if said else not notes), notes


def test_what_jira_here_does_not_do_is_left_to_the_person():
    for given in ({"operation": "transitions", "issueKey": "A-1"}, {"operation": "create", "summary": "no project"},
                  {"resource": "issueAttachment", "operation": "get", "attachmentId": "9"}, {"resource": "other"}):
        assert one("jira", given)[0][0] == "code"


def test_another_workflow_is_to_be_chosen():
    for given, name in (({"workflowId": _chosen("w-of-a-test", "Send the invoice"), "options": {}}, "Send the invoice"), ({"workflowId": "12"}, "12")):
        made, notes, _said = one("executeWorkflow", given, 1.2)
        assert made == ("runWorkflow", {"workflow": None, "send": "all", "wait": True}) and name in notes
    made, _notes, _said = one("executeWorkflow", {"workflowId": _chosen("1"), "mode": "each", "options": {"waitForSubWorkflow": False}}, 1.2)
    assert made[1] == {"workflow": None, "send": "each", "wait": False}
    assert one("executeWorkflow", {"source": "url", "workflowUrl": "https://a.example.com/w.json"})[0][0] == "code"


def test_a_mailbox_starts_it():
    made, notes, said = one("emailReadImap", {"postProcessAction": "nothing", "downloadAttachments": True, "options": {}}, 2,
                            reads="={{ $json.subject }} {{ $json.textPlain }} {{ $json.textHtml }} {{ $json.from }} {{ $binary.attachment_0.fileName }}")
    assert made == ("emailTrigger", {"folder": "INBOX", "every": 1, "after": "leave", "attachments": True}) and not notes
    assert said == "{{ json.subject }} {{ json.text }} {{ json.html }} {{ json.from.address }} {{ binary.attachment_1.name }}"
    made, notes, said = one("emailReadImap", {"mailbox": "Orders", "format": "resolved", "options": {"customEmailConfig": '["ALL"]'}}, 2,
                            reads="={{ $json.text }} {{ $json.from.text }} {{ $json.messageId }}")
    assert made[1] == {"folder": "Orders", "every": 1, "after": "read", "attachments": True} and "customEmailConfig" in notes
    assert said == "{{ json.text }} {{ json.from.address }} {{ json.message_id }}"


def test_a_chat_starts_it():
    made, notes, said = one("telegramTrigger", {"updates": ["message"], "additionalFields": {"chatIds": "-100, 5"}}, 1.2,
                            reads="={{ $json.message.text }} {{ $json.message.chat.id }}")
    assert made == ("telegramTrigger", {"chats": "-100, 5"}) and not notes
    assert said == "{{ json.telegram.message.text }} {{ json.telegram.message.chat.id }}"
    made, notes, _said = one("telegramTrigger", {"updates": ["message", "callback_query"], "additionalFields": {"download": True}}, 1.2)
    assert "callback_query" in notes and "additionalFields.download" in notes
    assert one("telegramTrigger", {"additionalFields": {"userIds": "={{ $vars.people }}"}}, 1.2)[0][0] == "code"  # never open to nobody knows whom
    # and what a message sent gives
    assert one("telegram", {"chatId": "1", "text": "x"}, 1.2, reads="={{ $json.result.message_id }}")[2] == "{{ json.telegram.message_id }}"


def test_jira_s_events_start_it():
    made, notes, said = one("jiraTrigger", {"events": ["jira:issue_created", "comment_created", "odd_event"], "additionalFields": {"filter": "project = ACME"}}, 1.1,
                            reads="={{ $json.issue.key }}")
    assert made == ("jiraTrigger", {"events": "jira:issue_created, comment_created", "jql": "project = ACME", "path": "jira"})
    assert said == "{{ json.issue.key }}" and "odd_event" in notes
    assert "jira:issue_deleted" in one("jiraTrigger", {"events": ["*"]}, 1.1)[0][1]["events"]


@pytest.mark.parametrize(("kind", "given", "made", "said"), [
    ("cron", {"triggerTimes": {"item": [{}]}}, {"mode": "at", "at": "14:00", "days": "every_day"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "everyHour", "minute": 5}]}}, {"mode": "cron", "cron": "5 * * * *"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "everyMinute"}]}}, {"mode": "every", "every": 1, "unit": "minutes"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "everyX", "value": 3, "unit": "hours"}]}}, {"mode": "every", "every": 3, "unit": "hours"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "everyWeek", "hour": 8, "minute": 30, "weekday": "5"}]}}, {"mode": "cron", "cron": "30 8 * * 5"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "everyMonth", "hour": 8, "dayOfMonth": 3}]}}, {"mode": "cron", "cron": "0 8 3 * *"}, ""),
    ("cron", {"triggerTimes": {"item": [{"mode": "custom", "cronExpression": "0 15 6 * * 1"}, {"hour": 3}]}}, {"mode": "cron", "cron": "15 6 * * 1"}, "triggerTimes"),
    ("interval", {"interval": 5, "unit": "minutes"}, {"mode": "every", "every": 5, "unit": "minutes"}, ""),
    ("interval", {}, {"mode": "every", "every": 1, "unit": "minutes"}, "interval: 1 s")])
def test_the_older_schedules(kind, given, made, said):
    found, notes, _read = one(kind, given)
    assert found == ("scheduleTrigger", made) and (said in notes if said else not notes)


def test_the_older_start():
    assert one("start")[0] == ("manualTrigger", {}) and one("cron", {"triggerTimes": {}})[0][0] == "code"
