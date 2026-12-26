# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: the step Jira — *What* (issue, comment, attachment, user), then its *Operation* — run against the fake
Jira of either kind; the window shows only the fields of the operation chosen; a file goes there and back whole."""
from __future__ import annotations

import io

import pytest

from flowyard import definitions, nodes
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.files import FileTooLarge
from flowyard.nodes.base import FILE_TOO_LARGE
from tests._engine import MemoryFiles, context, definition, edge, node
from tests.fake_jira import KINDS, installed


@pytest.fixture(params=list(KINDS))
def jira(request, monkeypatch):
    return request.param, installed(monkeypatch, request.param)


def run(kind, params, items=({"json": {}},), files=None):
    values, host = KINDS[kind]
    step = dict(node("j", "jira", "Jira", params, 200), credentials={"jira": 1})
    records = []
    outcome = walk.run(definition([node("m", "manualTrigger", "Start"), step], [edge("m", "j")]), start_node_id="m",
                       first_items=list(items), on_step=records.append,
                       context=context(files=files or MemoryFiles(), allowed_hosts=[host],
                                       credential=lambda _chosen: Values(dict(values), [host], kind, "Jira")))
    return outcome, records[-1]


def out(record):
    return [item["json"] for item in record.outputs.get("main", [])]


def test_an_issue_created_from_an_item(jira):
    kind, fake = jira
    outcome, record = run(kind, {"what": "issue", "issue_operation": "create", "project": "ACME", "issue_type": "Task",
                                 "summary": "{{ json.title }}", "description": "First line\nsecond",
                                 "priority": "High", "labels": "web, urgent",
                                 "more_fields": {"customfield_10010": "x"}},
                          items=({"json": {"title": "Broken page"}},))
    assert outcome.status == "success", outcome
    [made] = out(record)
    issue = fake.issues[made["key"]]
    assert issue["fields"]["summary"] == "Broken page"
    sent = fake.bodies[0]["fields"]
    assert sent["issuetype"] == {"name": "Task"} and sent["priority"] == {"name": "High"}
    assert sent["labels"] == ["web", "urgent"] and sent["customfield_10010"] == "x"
    assert isinstance(sent["description"], dict) == (kind == "jira_cloud")


def test_a_search_gives_an_item_for_each_issue(jira):
    kind, fake = jira
    for number in range(1, 6):
        fake.add_issue(f"ACME-{number}", f"Issue {number}")
    _outcome, record = run(kind, {"what": "issue", "issue_operation": "search", "jql": "project = ACME",
                                  "return_all": True})
    assert [one["key"] for one in out(record)] == [f"ACME-{n}" for n in range(1, 6)]
    _outcome, record = run(kind, {"what": "issue", "issue_operation": "search", "jql": "project = ACME",
                                  "return_all": False, "limit": 2})
    assert len(out(record)) == 2
    for none in (0, -1, "", None):  # 0 gave nothing at all, and the run was green
        _outcome, record = run(kind, {"what": "issue", "issue_operation": "search", "jql": "project = ACME", "return_all": False, "limit": none})
        assert len(out(record)) == 5


def test_the_status_changes_and_a_comment_is_added(jira):
    kind, fake = jira
    fake.add_issue("ACME-1", "One")
    _outcome, record = run(kind, {"what": "issue", "issue_operation": "change_status", "key": "ACME-1",
                                  "status": "Done"})
    assert out(record) == [{"key": "ACME-1", "status": "Done"}]
    _outcome, record = run(kind, {"what": "comment", "comment_operation": "add", "key": "ACME-1", "text": "Fixed."})
    assert out(record)[0]["body_text"] == "Fixed."


def test_a_file_of_the_item_attached_and_downloaded_back(jira):  # Review Focus 5
    kind, fake = jira
    fake.add_issue("ACME-1", "One")
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"report body"), "report.txt", "text/plain")
    _outcome, record = run(kind, {"what": "attachment", "attachment_operation": "add", "key": "ACME-1",
                                  "file": "data"},
                           items=({"json": {}, "binary": {"data": ref.to_json()}},), files=files)
    [added] = out(record)
    assert added["filename"] == "report.txt"
    _outcome, record = run(kind, {"what": "attachment", "attachment_operation": "download",
                                  "attachment_id": added["id"], "into": "copy"}, files=files)
    copy = record.outputs["main"][0]["binary"]["copy"]
    assert copy["name"] == "report.txt" and files.files[copy["id"]] == b"report body"


def test_a_download_over_the_cap_is_refused_in_words(jira, monkeypatch):  # Review Focus 5
    kind, fake = jira
    fake.add_issue("ACME-1", "One")
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"x"), "a.txt", "text/plain")
    _outcome, record = run(kind, {"what": "attachment", "attachment_operation": "add", "key": "ACME-1"},
                           items=({"json": {}, "binary": {"data": ref.to_json()}},), files=files)
    attachment = out(record)[0]["id"]

    def too_large(*_args):
        raise FileTooLarge(5 * 2**20)

    monkeypatch.setattr(files, "save", too_large)
    outcome, record = run(kind, {"what": "attachment", "attachment_operation": "download",
                                 "attachment_id": attachment}, files=files)
    assert outcome.status == "error"
    assert (record.error["message"], record.error["values"]) == (FILE_TOO_LARGE, {"mb": 5})


def test_the_window_shows_only_the_fields_of_the_operation():
    step = nodes.REGISTRY["jira"]

    def shown(**params):
        merged = step.merged_params(params)
        return {param["name"] for param in step.params
                if definitions._shown(step, merged, param.get("shown_when") or {})}

    create = shown(what="issue", issue_operation="create")
    assert {"project", "issue_type", "summary", "description"} <= create and "key" not in create and "jql" not in create
    assert {"key", "text"} <= shown(what="comment", comment_operation="add")
    assert "key" not in shown(what="attachment", attachment_operation="download")
    assert {"email", "name"} <= shown(what="user", user_operation="create")


def test_labels_of_commas_only_change_no_labels(jira):
    """Review of plans 70-71: ", ," sent labels [] and cleared the issue's labels."""
    kind, fake = jira
    fake.add_issue("ACME-1", "One")
    run(kind, {"what": "issue", "issue_operation": "update", "key": "ACME-1", "summary": "Two", "labels": " , ,"})
    assert "labels" not in fake.bodies[-1]["fields"]


def test_a_search_gives_at_most_fifty_unless_all_are_asked_and_all_stop_at_the_run_s_cap(jira, monkeypatch):
    """Review of plans 69-73, minor 15: a broad JQL never pulls every issue into memory by default."""
    from flowyard.engine import walk

    kind, fake = jira
    for number in range(1, 61):
        fake.add_issue(f"ACME-{number}", f"Issue {number}")
    _outcome, record = run(kind, {"what": "issue", "issue_operation": "search", "jql": "project = ACME"})
    assert len(out(record)) == 50
    monkeypatch.setattr(walk, "MAX_ITEMS", 55)
    _outcome, record = run(kind, {"what": "issue", "issue_operation": "search", "jql": "project = ACME",
                                  "return_all": True})
    assert len(out(record)) == 55


def test_a_new_user_s_password_is_never_a_field_of_the_step():  # review of plans 69-73, minor 16
    """Jira makes the password (the person sets theirs); a password in a step would be readable by every reader of the
    workflow."""
    from flowyard.nodes.services.jira import Jira

    assert "password" not in [param["name"] for param in Jira.params]
