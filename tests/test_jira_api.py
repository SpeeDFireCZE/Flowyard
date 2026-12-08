# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: one client for Jira Cloud and Jira Data Center (flowyard/nodes/services/jira_api.py), every operation
against the fake Jira of tests/fake_jira.py of both kinds: the paths, the authentication, ADF for Cloud, the pages of
a search, Jira's errors in words, and no token in an error."""
from __future__ import annotations

import json

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import StepFailed
from flowyard.nodes.services import jira_api
from tests.fake_jira import API_TOKEN, KINDS, PAT, installed


@pytest.fixture(params=list(KINDS))
def jira(request, monkeypatch):
    kind = request.param
    fake = installed(monkeypatch, kind)
    values, host = KINDS[kind]
    saved = []

    def save(stream, name, media_type):
        saved.append((name, stream.read(), media_type))
        return {"name": name}

    api = jira_api.JiraApi(Values(dict(values), [host], kind, "Jira"), timeout=10, allowed=[host], save_file=save)
    return api, fake, saved


def test_an_issue_is_created_read_updated_and_deleted(jira):
    api, fake, _saved = jira
    made = api.create_issue({"project": {"key": "ACME"}, "issuetype": {"name": "Task"}, "summary": "Hello",
                             "description": "line one\nline two\n\nanother paragraph"})
    found = api.get_issue(made["key"], None)
    assert found["fields"]["summary"] == "Hello"
    assert found["fields"]["description_text"] == "line one\nline two\n\nanother paragraph"
    api.update_issue(made["key"], {"summary": "Changed", "description": "new"})
    assert api.get_issue(made["key"], None)["fields"]["description_text"] == "new"
    api.delete_issue(made["key"], subtasks=True)
    assert made["key"] not in fake.issues
    assert fake.requests[-1].startswith("DELETE ") and fake.requests[0].startswith(
        "POST " + ("/rest/api/3/issue" if fake.cloud else "/jira/rest/api/2/issue"))


def test_a_search_reads_every_page_once_and_stops_at_a_limit(jira):  # Review Focus 2
    api, fake, _saved = jira
    for number in range(1, 6):
        fake.add_issue(f"ACME-{number}", f"Issue {number}")
    assert [issue["key"] for issue in api.search("project = ACME", None, None)] == [f"ACME-{n}" for n in range(1, 6)]
    assert [issue["key"] for issue in api.search("project = ACME", ["summary"], 3)] == ["ACME-1", "ACME-2", "ACME-3"]


def test_the_status_changes_by_its_name(jira):
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    api.change_status("ACME-1", "in progress")
    assert fake.issues["ACME-1"]["fields"]["status"] == {"name": "In Progress"}
    with pytest.raises(StepFailed) as refused:
        api.change_status("ACME-1", "Nowhere")
    assert "In Progress" in str(refused.value.values) and "Done" in str(refused.value.values)


def test_the_changelog_of_either_kind(jira):
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    assert [entry["id"] for entry in api.changelog("ACME-1")] == ["0", "1", "2"]


def test_comments_added_read_changed_and_deleted(jira):
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    made = [api.add_comment("ACME-1", f"comment {number}") for number in range(3)]
    assert [one["body_text"] for one in api.comments("ACME-1")] == ["comment 0", "comment 1", "comment 2"]
    api.update_comment("ACME-1", made[1]["id"], "changed")
    assert api.get_comment("ACME-1", made[1]["id"])["body_text"] == "changed"
    api.delete_comment("ACME-1", made[0]["id"])
    assert len(api.comments("ACME-1")) == 2


def test_an_attachment_added_listed_downloaded_and_removed(jira):
    api, fake, saved = jira
    fake.add_issue("ACME-1", "One")
    [added] = api.add_attachment("ACME-1", "notes.txt", b"hello jira")
    assert [one["filename"] for one in api.attachments("ACME-1")] == ["notes.txt"]
    meta, _file = api.download(added["id"])
    assert meta["filename"] == "notes.txt" and saved[-1][:2] == ("notes.txt", b"hello jira")
    api.remove_attachment(added["id"])
    assert api.attachments("ACME-1") == []


def test_a_notification_to_the_people_chosen(jira):
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    api.notify("ACME-1", "Look", "Please look at it.", {"reporter": True, "watchers": True})
    assert fake.notified == [{"subject": "Look", "textBody": "Please look at it.",
                              "to": {"reporter": True, "watchers": True}}]


def test_a_user_created_read_and_deleted(jira):
    api, fake, _saved = jira
    made = api.create_user("nora@example.com", "nora")
    which = made.get("accountId") or made["name"]
    assert api.get_user(which)["emailAddress"] == "nora@example.com"
    api.delete_user(which)
    assert fake.users == {}


def test_a_webhook_registered_and_removed(jira):
    api, fake, _saved = jira
    found = api.register_webhook("Flowyard 7", "https://flowyard.example.com/webhook/jira-abc?token=t",
                                 ["jira:issue_created"], "project = ACME", "a-secret")
    body = fake.webhooks[found]
    assert body["events"] == ["jira:issue_created"] and body["url"].endswith("token=t")
    assert body["filters"] == {"issue-related-events-section": "project = ACME"}
    assert ("secret" in body) == fake.cloud  # Data Center signs nothing
    api.remove_webhook(found)
    assert fake.webhooks == {}


def test_jira_s_own_words_and_never_a_token(jira):
    api, fake, _saved = jira
    with pytest.raises(StepFailed) as missing:
        api.get_issue("ACME-404", None)
    assert "Issue does not exist" in str(missing.value.values)
    fake.down = True
    with pytest.raises(StepFailed) as down:
        api.get_issue("ACME-1", None)
    assert API_TOKEN not in str(down.value.values) and PAT not in str(down.value.values)


def test_text_and_atlassian_document_format():
    doc = jira_api.adf_from_text("a\nb\n\nc")
    assert doc == {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "a"}, {"type": "hardBreak"},
                                          {"type": "text", "text": "b"}]},
        {"type": "paragraph", "content": [{"type": "text", "text": "c"}]}]}
    assert jira_api.text_from_adf(doc) == "a\nb\n\nc"
    assert jira_api.adf_from_text("") == {"type": "doc", "version": 1, "content": []}
    assert jira_api.text_from_adf({"type": "doc", "content": [{"type": "paragraph", "content": [
        {"type": "mention", "attrs": {"text": "@Nora"}}, {"type": "text", "text": " look"}]}]}) == "@Nora look"
    assert jira_api.text_from_adf("plain already") == "plain already" and jira_api.text_from_adf(None) == ""


def test_data_center_s_content_address_must_be_its_own_and_https(monkeypatch):
    """Review of plans 70-71 (code-simplifier's note): only the host was compared; an http address on the same host
    would have carried the token in clear."""
    from flowyard.engine import StepFailed as Failed
    from tests.fake_jira import installed

    fake = installed(monkeypatch, "jira_dc")
    values, host = KINDS["jira_dc"]
    api = jira_api.JiraApi(Values(dict(values), [host], "jira_dc", "Jira"), timeout=10, allowed=[host],
                           save_file=lambda stream, name, kind: {"name": name})
    fake.add_issue("ACME-1", "One")
    [added] = api.add_attachment("ACME-1", "a.txt", b"x")
    for elsewhere in ("http://jira.example.com/jira/secure/attachment/1/a.txt",
                      "https://jira.example.com:8443/jira/secure/attachment/1/a.txt"):
        fake.attachments[added["id"]]["content"] = elsewhere
        with pytest.raises(Failed) as refused:
            api.download(added["id"])
        assert refused.value.message == jira_api.NO_FILE
    assert not any(request.startswith("GET /jira/secure/") for request in fake.requests)


def test_a_status_without_a_name_reads_as_none_offered(jira, monkeypatch):
    """Review of plans 70-71: a transition whose names are null was offered as "None"."""
    import httpx

    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    original = fake.handle

    def nameless(request):
        if request.url.path.endswith("/transitions") and request.method == "GET":
            return httpx.Response(200, json={"transitions": [{"id": "1", "name": None, "to": {"name": None}}]})
        return original(request)

    monkeypatch.setattr(jira_api, "TRANSPORT", httpx.MockTransport(nameless))
    with pytest.raises(StepFailed) as refused:
        api.change_status("ACME-1", "None")
    assert "None" not in refused.value.values["offered"]


ADDRESS_OF_A_STEP = "https://flowyard.example.com/webhook/jira-abc?token=fy_wh_the-step-token"


def test_the_webhooks_at_an_address_are_found(jira):  # review of plans 69-73: a lost answer's webhook adopted
    api, fake, _saved = jira
    one = api.register_webhook("Flowyard 7", ADDRESS_OF_A_STEP, ["jira:issue_created"], "", "s")
    api.register_webhook("Other", "https://elsewhere.example.com/hook", ["jira:issue_created"], "", "s")
    assert api.webhooks_at(ADDRESS_OF_A_STEP) == [one]


def test_an_empty_answer_to_a_registration_finds_the_webhook_by_its_address(jira):
    api, fake, _saved = jira
    fake.empty_created = True
    found = api.register_webhook("Flowyard 7", ADDRESS_OF_A_STEP, ["jira:issue_created"], "", "s")
    assert found in fake.webhooks and fake.webhooks[found]["url"] == ADDRESS_OF_A_STEP


def test_a_refused_registration_never_says_the_step_s_token_nor_the_secret(jira):  # review, minor 10
    api, fake, _saved = jira
    fake.bad_webhook = True  # Jira's refusal repeats the address, its token in it
    with pytest.raises(StepFailed) as refused:
        api.register_webhook("Flowyard 7", ADDRESS_OF_A_STEP, ["jira:issue_created"], "", "the-signing-secret")
    said = json.dumps(refused.value.values)
    assert "fy_wh_the-step-token" not in said and "the-signing-secret" not in said and refused.value.values["status"] == 400


def test_a_downloaded_attachment_keeps_its_name_when_the_content_comes_without_it(jira):  # review, declined item
    """Cloud's content comes from its media host after a redirect, maybe with no name: the attachment's own is kept."""
    api, fake, saved = jira
    fake.add_issue("ACME-1", "One")
    [added] = api.add_attachment("ACME-1", "notes.txt", b"hello jira")
    fake.nameless_content = True
    api.download(added["id"])
    assert saved[-1][:2] == ("notes.txt", b"hello jira")
