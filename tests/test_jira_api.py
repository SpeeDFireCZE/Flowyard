# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 70: one client for Jira Cloud and Jira Data Center (flowyard/nodes/services/jira_api.py), every operation
against the fake Jira of tests/fake_jira.py of both kinds: the paths, the authentication, ADF for Cloud, the pages of
a search, Jira's errors in words, and no token in an error."""
from __future__ import annotations

import io
import json
from urllib.parse import urlsplit

import httpx
import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import StepFailed
from flowyard.nodes.services import jira_adf, jira_api
from tests.fake_jira import API_TOKEN, KINDS, PAT, installed
from tests.fakes.http import transport


@pytest.fixture(params=list(KINDS))
def jira(request, monkeypatch):
    kind = request.param
    fake = installed(monkeypatch, kind)
    values, host = KINDS[kind]
    saved = []

    def save(stream, name, media_type):
        saved.append((name, stream.read(), media_type))
        return {"name": name}

    api = jira_api.JiraApi(Values(dict(values), [host], kind, "Jira"), seconds=lambda: 10, allowed=[host], save_file=save)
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
    [added] = api.add_attachment("ACME-1", "notes.txt", io.BytesIO(b"hello jira"), "text/plain")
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
    doc = jira_adf.adf_from_text("a\nb\n\nc")
    assert doc == {"type": "doc", "version": 1, "content": [
        {"type": "paragraph", "content": [{"type": "text", "text": "a"}, {"type": "hardBreak"},
                                          {"type": "text", "text": "b"}]},
        {"type": "paragraph", "content": [{"type": "text", "text": "c"}]}]}
    assert jira_adf.text_from_adf(doc) == "a\nb\n\nc"
    assert jira_adf.adf_from_text("") == {"type": "doc", "version": 1, "content": []}
    assert jira_adf.text_from_adf({"type": "doc", "content": [{"type": "paragraph", "content": [
        {"type": "mention", "attrs": {"text": "@Nora"}}, {"type": "text", "text": " look"}]}]}) == "@Nora look"
    assert jira_adf.text_from_adf("plain already") == "plain already" and jira_adf.text_from_adf(None) == ""


def _node(kind, *children, **attrs):
    return {"type": kind, "content": [{"type": "text", "text": one} if isinstance(one, str) else one for one in children],
            "attrs": attrs}


@pytest.mark.parametrize(("node", "said"), [
    (_node("taskList", _node("taskItem", "back it up", state="TODO"), _node("taskItem", "tell Ada", state="DONE")),
     "[ ] back it up\n\n[x] tell Ada"),
    (_node("decisionList", _node("decisionItem", "We ship on Monday")), "We ship on Monday"),
    (_node("paragraph", "Due ", {"type": "date", "attrs": {"timestamp": "1798761600000"}}, "."), "Due 2027-01-01."),
    (_node("paragraph", "See ", {"type": "inlineCard", "attrs": {"url": "https://a.example/1"}}), "See https://a.example/1"),
    ({"type": "blockCard", "attrs": {"url": "https://a.example/2"}}, "https://a.example/2"),
    (_node("mediaSingle", {"type": "media", "attrs": {"id": "1"}}, _node("caption", "The door")), "The door"),
    (_node("table", _node("tableRow", _node("tableHeader", _node("paragraph", "Name")), _node("tableHeader", _node("paragraph", "Age"))),
           _node("tableRow", _node("tableCell", _node("paragraph", "Ada")), _node("tableCell", _node("paragraph", "36")))),
     "Name\tAge\n\nAda\t36"),
    (_node("listItem", _node("paragraph", "one"), _node("bulletList", _node("listItem", _node("paragraph", "in")))), "one\n\nin"),
    (_node("expand", _node("paragraph", "hidden"), title="More"), "hidden"),
    (_node("paragraph", {"type": "date", "attrs": {"timestamp": "soon"}}, {"type": "somethingNew"}, "x"), "x")])
def test_nothing_somebody_wrote_is_left_out_of_the_text(node, said):
    """Audit of 24. 12. 2026: action items, decisions, dates and captions were, and a table's cells stood glued together."""
    assert jira_adf.text_from_adf({"type": "doc", "version": 1, "content": [node]}) == said


def test_a_document_nested_without_end_is_read_as_far_as_people_write():
    deep = _node("paragraph", "bottom")
    for _level in range(5000):
        deep = {"type": "blockquote", "content": [deep]}
    assert jira_adf.text_from_adf({"type": "doc", "content": [deep, _node("paragraph", "after")]}) == "after"


def test_data_center_s_content_is_asked_at_the_credential_s_address_whatever_jira_calls_itself(monkeypatch):
    """Review of plans 70-71 (code-simplifier's note): an http address on the same host would have carried the token in
    clear. Audit of 24. 12. 2026: a Jira reached by another address than the one it knows itself by gave no file at all."""
    kind = "jira_dc"
    fake = installed(monkeypatch, kind)
    values, host = KINDS[kind]
    api = jira_api.JiraApi(Values(dict(values), [host], kind, "Jira"), seconds=lambda: 10, allowed=[host],
                           save_file=lambda stream, name, _type: {"name": name, "data": stream.read()})
    fake.add_issue("ACME-1", "One")
    [added] = api.add_attachment("ACME-1", "a.txt", io.BytesIO(b"x"), "text/plain")
    path = urlsplit(fake.attachments[added["id"]]["content"]).path
    asked = []
    original = fake.handle
    monkeypatch.setattr(jira_api, "TRANSPORT", transport(lambda request: asked.append(str(request.url)) or original(request)))
    for elsewhere in ("http://jira.example.com", "https://jira.example.com:8443", "http://jira-internal:8080"):
        fake.attachments[added["id"]]["content"] = elsewhere + path
        assert api.download(added["id"])[1] == {"name": "a.txt", "data": b"x"}
    assert {url.split("/jira/")[0] for url in asked} == {f"https://{host}"}  # never elsewhere, never in clear
    fake.attachments[added["id"]]["content"] = None
    with pytest.raises(StepFailed) as refused:
        api.download(added["id"])
    assert refused.value.message == jira_api.NO_FILE


def test_a_status_without_a_name_reads_as_none_offered(jira, monkeypatch):
    """Review of plans 70-71: a transition whose names are null was offered as "None"."""
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    original = fake.handle

    def nameless(request):
        if request.url.path.endswith("/transitions") and request.method == "GET":
            return httpx.Response(200, json={"transitions": [{"id": "1", "name": None, "to": {"name": None}}, {"id": "2", "to": "x"}, None]})
        return original(request)

    monkeypatch.setattr(jira_api, "TRANSPORT", transport(nameless))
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
    [added] = api.add_attachment("ACME-1", "notes.txt", io.BytesIO(b"hello jira"), "text/plain")
    fake.nameless_content = True
    api.download(added["id"])
    assert saved[-1][:2] == ("notes.txt", b"hello jira")


# --- what Jira, a proxy or an item may give (audit of 24. 12. 2026) ---------------------------------------------------

@pytest.mark.parametrize("value", ["..", ".", " .. ", "", None])
def test_an_id_that_leads_a_step_up_is_none(jira, value):
    """A comment called ".." was the whole issue: *Delete a comment* deleted it."""
    api, fake, _saved = jira
    fake.add_issue("ACME-1", "One")
    for call in (lambda: api.delete_comment("ACME-1", value), lambda: api.remove_attachment(value),
                 lambda: api.add_comment(value, "x"), lambda: api.remove_webhook(value)):
        with pytest.raises(StepFailed) as refused:
            call()
        assert refused.value.message == jira_api.NO_ID
    assert fake.requests == [] and "ACME-1" in fake.issues


def test_a_document_of_another_issue_goes_on_as_jira_takes_it(jira):
    """`{{ json.fields.description }}` of an issue of Cloud is a document; it was sent as Python's text of it."""
    api, fake, _saved = jira
    document = {"type": "doc", "version": 1, "content": [_node("paragraph", "Copied")]}
    made = api.create_issue({"project": {"key": "ACME"}, "issuetype": {"name": "Task"}, "summary": "S", "description": document})
    assert fake.bodies[-1]["fields"]["description"] == (document if fake.cloud else "Copied")
    api.add_comment(made["key"], document)
    assert fake.bodies[-1]["body"] == (document if fake.cloud else "Copied")


def _answering(monkeypatch, handle):
    monkeypatch.setattr(jira_api, "TRANSPORT", transport(handle))


def test_a_page_for_ever_the_same_ends_the_list(jira, monkeypatch):
    api, _fake, _saved = jira
    issues = [{"id": str(number), "key": f"A-{number}", "fields": {}} for number in range(100)]
    asked = []

    def same(request):
        asked.append(request.url.path)
        return httpx.Response(200, json={"issues": issues, "comments": issues, "nextPageToken": "again", "total": 10**6})

    _answering(monkeypatch, same)
    assert len(api.search("project = A", None, None)) == 100 and len(asked) <= 2
    assert len(api.comments("A-1")) == 100


def test_an_issue_that_moves_to_the_next_page_meanwhile_comes_once(monkeypatch):
    """Data Center counts from the start of the list: a new issue moved one over, and it came twice."""
    installed(monkeypatch, "jira_dc")
    values, host = KINDS["jira_dc"]
    api = jira_api.JiraApi(Values(dict(values), [host], "jira_dc", "Jira"), seconds=lambda: 10, allowed=[host])
    pages = {0: ["A-3", "A-2"], 2: ["A-2", "A-1"], 4: []}
    _answering(monkeypatch, lambda request: httpx.Response(200, json={
        "issues": [{"key": key} for key in pages[json.loads(request.content)["startAt"]]], "total": 4}))
    assert [one["key"] for one in api.search("x", None, None)] == ["A-3", "A-2", "A-1"]


def test_a_long_list_looks_at_the_run_and_holds_no_more_than_a_step_may_give(jira, monkeypatch):
    from flowyard.engine import walk

    api, _fake, _saved = jira
    page = [0]

    def more(_request):
        page[0] += 1
        issues = [{"key": f"A-{page[0]}-{number}", "fields": {"x": "y" * 1000}} for number in range(100)]
        return httpx.Response(200, json={"issues": issues, "nextPageToken": str(page[0]), "total": 10**6})

    _answering(monkeypatch, more)
    monkeypatch.setattr(walk, "MAX_BYTES", 2**20)
    with pytest.raises(StepFailed) as large:
        api.search("x", None, None)
    assert large.value.message == walk.TOO_MUCH_DATA and page[0] < 20
    looks = []

    def look():
        looks.append(1)
        if len(looks) > 3:
            raise StepFailed("The run ended.")

    api.look = look
    with pytest.raises(StepFailed) as ended:
        api.search("x", None, None)
    assert ended.value.message == "The run ended."


@pytest.mark.parametrize(("status", "body", "said"), [
    (401, {"errors": [{"title": "Unauthorized", "detail": "x"}]}, "Unauthorized"),
    (400, {"errorMessages": ["No such project"], "errors": {"summary": "is required"}}, "No such project; summary: is required"),
    (403, {"message": "Client must be authenticated", "status-code": 403}, "Client must be authenticated"),
    (400, {"errors": None, "errorMessages": None}, '{"errors": null, "errorMessages": null}')])
def test_a_refusal_is_said_however_it_is_written(jira, monkeypatch, status, body, said):
    api, _fake, _saved = jira
    _answering(monkeypatch, lambda _request: httpx.Response(status, json=body))
    with pytest.raises(StepFailed) as refused:
        api.get_issue("ACME-1", None)
    assert refused.value.values == {"status": status, "detail": said}


def test_a_page_in_place_of_an_answer_says_what_came(jira, monkeypatch):
    api, _fake, _saved = jira
    _answering(monkeypatch, lambda _request: httpx.Response(502, text="<h1>Bad\nGateway</h1>"))
    with pytest.raises(StepFailed) as refused:
        api.get_issue("ACME-1", None)
    assert refused.value.values == {"status": 502, "detail": "<h1>Bad Gateway</h1>"}
    for odd in (None, [], "x"):
        _answering(monkeypatch, lambda _request, odd=odd: httpx.Response(200, json=odd))
        with pytest.raises(StepFailed) as refused:
            api.get_issue("ACME-1", None)
        assert refused.value.message == jira_api.ODD
