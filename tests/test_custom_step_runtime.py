# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 3: how a custom step runs. Its operation's blocks in order: an http block sends through Flowyard's
guarded client, only to a host the step lists, signing in only when it says so; a script works in the Code step's
sandbox; items makes the items that go out. A step never sees a credential's values."""
from __future__ import annotations

import copy
import json

import pytest

from flowyard import nodes
from flowyard.credentials.runtime import Values
from flowyard.custom_steps import format as step_format
from flowyard.custom_steps import registry
from flowyard.engine import walk
from flowyard.net.client import MESSAGES
from tests._engine import context, definition, edge, node
from tests.fakes.http import Handler, serving

SEEN: list[dict] = []


class _Api(Handler):
    def _answer(self, payload):
        self.answer(200, payload)

    other = ""  # the address of the same server on another host (127.0.0.2)
    scrolled = 0

    def do_GET(self):  # noqa: N802 - the name http.server calls
        SEEN.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization"),
                     "host": self.server.server_address[0], **({"sent": True} if self.headers.get("Content-Length") else {})})
        if self.path.startswith("/pages"):  # three pages, ?page=1..3 (plan 61)
            page = int(self.path.split("page=")[1].split("&")[0] or 0)
            self._answer({"items": [{"page": page, "n": n} for n in range(2)], "next": page + 1 if page < 3 else None})
            return
        if self.path.startswith("/scroll"):  # one id for every page; three of them and an empty one
            _Api.scrolled += 1
            self._answer({"id": "s1", "hits": [{"n": _Api.scrolled}] if _Api.scrolled < 4 else []})
            return
        if self.path == "/empty":
            self._answer({"kind": "list"})
            return
        if self.path == "/report.pdf":
            self.answer(200, b"%PDF-1.7\xff\x00%", "application/pdf")
            return
        if self.path == "/ok":
            self.answer(200, b"OK\n", "text/plain")
            return
        if self.path == "/plain.bin":
            self.answer(200, b"hello", "application/octet-stream")
            return
        if self.path.startswith("/hop"):  # sends the caller on to a host the step does not list
            self.answer(302, Location=f"{_Api.other}/secret")
            return
        self._answer({"result": [{"id": "z1", "name": "one"}, {"id": "z2", "name": "two"}], "success": True})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        SEEN.append({"method": "POST", "path": self.path, "auth": self.headers.get("Authorization"),
                     "body": json.loads(self.rfile.read(length) or b"null")})
        self._answer({"success": True, "id": "purge-1"})


@pytest.fixture(scope="module")
def api():
    with serving(_Api) as address, serving(_Api, "127.0.0.2") as other:
        _Api.other = f"http://{other}"
        yield f"http://{address}"


def _step(api, allowed=("127.0.0.1",)):
    data = {"format": 1, "id": "test.shop", "version": "1.0.0", "name": "Shop", "icon": "httpRequest",
            "allowed": {"http": list(allowed)}, "credential": {"kind": "bearer"},
            "fields": [{"name": "zone", "label": "Zone", "kind": "text"}, {"name": "base", "label": "Base", "kind": "text"}],
            "operations": [
                {"name": "list", "label": "List", "fields": ["base"],
                 "blocks": [{"use": "http", "method": "GET", "url": "{{ params.base or '" + api + "' }}/zones",
                             "sign_in": True},
                            {"use": "items", "from": "{{ answer.body.result }}"}]},
                {"name": "purge", "label": "Purge", "fields": ["zone"],
                 "blocks": [{"use": "http", "method": "POST", "url": api + "/zones/{{ params.zone }}/purge",
                             "body": {"everything": True, "for": "{{ json.who }}"}},
                            {"use": "script", "name": "tidy"}]}],
            "scripts": {"tidy": "return { done: answer.body.success, id: answer.body.id, zone: params.zone };"}}
    step = registry.node_type(copy.deepcopy(data))
    nodes.REGISTRY[step.type] = step
    return step


@pytest.fixture
def cleanup():
    yield
    for name in [name for name in nodes.REGISTRY if name.startswith(registry.PREFIX)]:
        del nodes.REGISTRY[name]


def _run(step, params, credential=True, item=None, **more):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step.type, "Shop", params, 200), credentials={"auth": 5} if credential else {})],
                      [edge("m", "c")])
    records = []
    given = Values({"token": "s3cret"}, ["127.0.0.1"], "bearer", "Shop key")
    outcome = walk.run(flow, start_node_id="m", first_items=[item or {"json": {"who": "ada"}}],
                       context=context(allowed_hosts=["127.0.0.1", "127.0.0.2"], credential=lambda _chosen: given, **more),
                       on_step=records.append)
    return outcome, records[-1]


def test_an_operation_sends_signs_in_and_makes_items(api, cleanup):
    outcome, record = _run(_step(api), {"operation": "list"})
    assert outcome.status == "success", outcome.error_message
    assert SEEN == [{"method": "GET", "path": "/zones", "auth": "Bearer s3cret", "host": "127.0.0.1"}]
    assert [item["json"] for item in record.outputs["main"]] == [{"id": "z1", "name": "one"}, {"id": "z2", "name": "two"}]


def test_a_script_shapes_the_answer_and_a_block_that_does_not_sign_in_sends_no_secret(api, cleanup):
    outcome, record = _run(_step(api), {"operation": "purge", "zone": "z7"})
    assert outcome.status == "success", outcome.error_message
    assert SEEN == [{"method": "POST", "path": "/zones/z7/purge", "auth": None,
                     "body": {"everything": True, "for": "ada"}}]
    assert [item["json"] for item in record.outputs["main"]] == [{"done": True, "id": "purge-1", "zone": "z7"}]


def test_a_host_the_step_does_not_list_gets_nothing(api, cleanup):
    outcome, record = _run(_step(api), {"operation": "list", "base": "http://127.0.0.2:9"})
    assert outcome.status == "error" and SEEN == []
    assert record.error["message"] == "This step may not reach {host}: it reaches only {hosts}."
    assert record.error["values"] == {"host": "127.0.0.2", "hosts": "127.0.0.1"}


def test_signing_in_without_a_credential_fails_and_sends_nothing(api, cleanup):
    outcome, record = _run(_step(api), {"operation": "list"}, credential=False)
    assert outcome.status == "error" and SEEN == [] and record.error["message"] == "Choose a credential."


def test_a_redirect_to_a_host_the_step_does_not_list_is_not_followed(api, cleanup):
    """Review of plans 55-59, Critical 1: each hop is checked against the step's list, not only the first."""
    outcome, record = _run(_step(api), {"operation": "list", "base": api + "/hop"})
    assert outcome.status == "error" and [one["host"] for one in SEEN] == ["127.0.0.1"]
    assert record.error["message"] == "This step may not reach {host}: it reaches only {hosts}."


def _one_block(api, block, scripts=None, more=()):
    data = {"format": 1, "id": "test.probe", "version": "1.0.0", "name": "Probe", "icon": "custom",
            "allowed": {"http": ["127.0.0.1"]}, "fields": [],
            "operations": [{"name": "go", "label": "Go", "fields": [], "blocks": [block, *more]}], "scripts": scripts or {}}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    return step


def test_a_step_file_sees_only_its_item_its_fields_and_its_answer(api, cleanup):
    """Review of plans 55-59, Minor 13: a stranger's step never reads the other steps' data or the project's
    variables, in an expression of its file or in its script."""
    outcome, record = _run(_one_block(api, {"use": "items", "from": "{{ [{'steps': steps, 'vars': vars, 'item': json}] }}"}),
                           {}, item={"json": {"who": "ada"}})
    assert outcome.status == "success", outcome.error_message
    shown = record.outputs["main"][0]["json"]
    assert shown["item"] == {"who": "ada"} and not shown.get("steps") and not shown.get("vars")
    outcome, record = _run(_one_block(api, {"use": "script", "name": "peek"},
                                      {"peek": "const more = Array.from(arguments).slice(4);"  # answer, params, json, page
                                               " return { steps: typeof steps === 'undefined' ? 'none' : steps,"
                                               " more: more };"}), {})
    assert outcome.status == "success", outcome.error_message
    assert [item["json"] for item in record.outputs["main"]] == [{"steps": "none", "more": [{}, "uat", {}]}]


def test_an_address_that_cannot_be_read_fails_with_its_sentence(api, cleanup):
    outcome, record = _run(_one_block(api, {"use": "http", "method": "GET", "url": "https://[::1]@api.example.com/"}), {})
    assert outcome.status == "error" and record.error["message"] == "This step may not reach {host}: it reaches only {hosts}."


# --- plan 61: EdgeGrid and paginate -----------------------------------------------------------------------------------

def _run_with(step, params, given, item=None):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step.type, "Probe", params, 200), credentials={"auth": 5})], [edge("m", "c")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[item or {"json": {}}],
                       context=context(allowed_hosts=["127.0.0.1", "127.0.0.2"], credential=lambda _chosen: given),
                       on_step=records.append)
    return outcome, records[-1]


EDGE = Values({"host": "127.0.0.1", "client_token": "akab-client", "client_secret": "the-client-secret-x",
               "access_token": "akab-access"}, ["127.0.0.1"], "akamai", "Akamai")


def _edge_step(url):
    data = {"format": 1, "id": "test.edge", "version": "1.0.0", "name": "Edge", "icon": "custom",
            "allowed": {"http": ["127.0.0.1", "127.0.0.2"]}, "credential": {"kind": "akamai"}, "fields": [],
            "operations": [{"name": "go", "label": "Go", "fields": [],
                            "blocks": [{"use": "http", "method": "GET", "url": url, "sign_in": True}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    return step


@pytest.fixture
def edgegrid_over_http(monkeypatch):
    """The test's API speaks plain HTTP; EdgeGrid goes only over https otherwise (review of plan 61, M6)."""
    from flowyard.custom_steps import runtime

    monkeypatch.setattr(runtime, "EDGEGRID_SCHEMES", ("https", "http"))


def test_an_akamai_credential_signs_each_request(api, cleanup, edgegrid_over_http):
    outcome, record = _run_with(_edge_step(api + "/papi/v1/groups?x=1"), {}, EDGE)
    assert outcome.status == "success", outcome.error_message
    [seen] = SEEN
    assert seen["path"] == "/papi/v1/groups?x=1"
    assert seen["auth"].startswith("EG1-HMAC-SHA256 client_token=akab-client;access_token=akab-access;")
    assert "the-client-secret-x" not in seen["auth"]


def test_an_address_akamai_cannot_be_asked_at_is_said_in_words(api, cleanup, edgegrid_over_http):
    outcome, _record = _run_with(_edge_step(api + "/papi/v1/a b\nc"), {}, EDGE)
    assert outcome.error_message == MESSAGES["bad_url"] and SEEN == []


def test_akamai_goes_only_to_its_own_host(api, cleanup, edgegrid_over_http):
    other = api.replace("127.0.0.1", "127.0.0.2")
    outcome, _record = _run_with(_edge_step(other + "/papi/v1/groups"), {}, EDGE)
    assert outcome.status == "error" and SEEN == []


def _pages_step(api, more="{{ answer.body.next }}", most=10, scripts=None):
    data = {"format": 1, "id": "test.pages", "version": "1.0.0", "name": "Pages", "icon": "custom",
            "allowed": {"http": ["127.0.0.1"]}, "fields": [], "scripts": scripts or {},
            "operations": [{"name": "go", "label": "Go", "fields": [], "blocks": [
                {"use": "http", "method": "GET", "url": api + "/pages?page={{ page }}"},
                {"use": "paginate", "start": 1, "more": more, "collect": "{{ answer.body['items'] }}", "max": most},
                {"use": "items", "from": "{{ answer }}"}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    return step


def test_paginate_collects_every_page(api, cleanup):
    outcome, record = _run_with(_pages_step(api), {}, None)
    assert outcome.status == "success", outcome.error_message
    assert [one["path"] for one in SEEN] == ["/pages?page=1", "/pages?page=2", "/pages?page=3"]
    assert [(item["json"]["page"], item["json"]["n"]) for item in record.outputs["main"]] == \
        [(1, 0), (1, 1), (2, 0), (2, 1), (3, 0), (3, 1)]


def test_paginate_stops_at_its_limit_and_says_that_there_is_more(api, cleanup):
    """Audit of 24. 12. 2026: `max` is in the step's file, which the author of a workflow never sees; 200 of 300 items came,
    green, without a word."""
    from flowyard.custom_steps import runtime

    outcome, record = _run_with(_pages_step(api, most=2), {}, None)
    assert outcome.status == "success", outcome.error_message
    assert len(SEEN) == 2 and len(record.outputs["main"]) == 4
    assert record.log == [{"message": runtime.MORE_PAGES, "values": {"count": 2}}]
    outcome, record = _run_with(_pages_step(api, most=3), {}, None)  # the last page is the last
    assert len(record.outputs["main"]) == 6 and not record.log


def test_paginate_ends_when_the_same_page_comes_again(api, cleanup):
    """An API that says page 1 comes after page 1 filled every one of `max` pages with copies of it."""
    outcome, record = _run_with(_pages_step(api, more="{{ 1 }}", most=50), {}, None)
    assert outcome.status == "success" and len(SEEN) == 2 and len(record.outputs["main"]) == 2 and not record.log


def test_paginate_goes_on_over_pages_that_collect_the_same(api, cleanup):
    """`more` may only say yes, and two pages in a row may have nothing to collect: the rest was not asked for, and nothing
    said so (review of the audit's changes)."""
    data = {"format": 1, "id": "test.jobs", "version": "1.0.0", "name": "Jobs", "allowed": {"http": ["127.0.0.1"]},
            "operations": [{"name": "go", "label": "Go", "blocks": [
                {"use": "http", "url": api + "/pages?page={{ (answer.body['items'][0].page + 1) if page else 1 }}"},
                {"use": "paginate", "more": "{{ answer.body['items'][0].page < 3 }}", "max": 20,
                 "collect": "{{ answer.body['items']|selectattr('page', 'equalto', 3)|list }}"},
                {"use": "items", "from": "{{ answer }}"}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    outcome, record = _run_with(step, {}, None)
    assert outcome.status == "success", outcome.error_message
    assert len(SEEN) == 3 and [one["json"]["n"] for one in record.outputs["main"]] == [0, 1]


def test_a_get_sends_no_body(api, cleanup):
    """Files made by an AI hold a body everywhere, and servers refuse a GET with one: 1.2.2 sent none, and the guide said so."""
    outcome, _record = _run(_one_block(api, {"use": "http", "url": api + "/empty", "body": {"a": 1}}), {})
    assert outcome.status == "success" and "sent" not in SEEN[-1]


def test_a_cursor_that_stays_the_same_gives_its_next_pages(api, cleanup):
    """As a scroll of Elasticsearch: one number for all pages, each answer another part, the last one empty."""
    _Api.scrolled = 0
    data = {"format": 1, "id": "test.scroll", "version": "1.0.0", "name": "Scroll", "allowed": {"http": ["127.0.0.1"]},
            "operations": [{"name": "go", "label": "Go", "blocks": [
                {"use": "http", "url": api + "/scroll?id={{ page or '' }}"},
                {"use": "paginate", "more": "{{ answer.body.id if answer.body.hits else none }}",
                 "collect": "{{ answer.body.hits }}", "max": 20}, {"use": "items", "from": "{{ answer }}"}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    outcome, record = _run_with(step, {}, None)
    assert outcome.status == "success", outcome.error_message
    assert [one["json"]["n"] for one in record.outputs["main"]] == [1, 2, 3]


def test_a_list_the_api_leaves_out_is_an_empty_one(api, cleanup):
    step = _one_block(api, {"use": "http", "url": api + "/empty"}, more=[
        {"use": "paginate", "more": "{{ none }}", "collect": "{{ answer.body.items }}", "max": 2},
        {"use": "items", "from": "{{ answer }}"}])
    outcome, record = _run(step, {})
    assert outcome.status == "success", outcome.error_message
    assert record.outputs["main"] == []


@pytest.mark.parametrize(("path", "body"), [
    ("/report.pdf", {"name": "report.pdf", "size": 11, "base64": "JVBERi0xLjf/ACU="}),
    ("/plain.bin", {"name": "plain.bin", "size": 5, "text": "hello"})])
def test_an_answer_that_is_a_file_is_the_body(api, cleanup, path, body):
    """It was null, and the file stayed in the run, reached by nobody."""
    from tests._engine import MemoryFiles

    files = MemoryFiles()
    outcome, record = _run(_one_block(api, {"use": "http", "url": api + path}), {}, files=files)
    assert outcome.status == "success", outcome.error_message
    assert record.outputs["main"][0]["json"]["body"] == body and not files.begun


def test_a_text_that_answers_is_the_words_alone(api, cleanup):
    """As HTTP Request gives it (plan 95)."""
    _outcome, record = _run(_one_block(api, {"use": "http", "url": api + "/ok"}), {})
    assert record.outputs["main"][0]["json"]["body"] == "OK"


def test_a_file_too_large_is_refused_in_words(api, cleanup, monkeypatch):
    from flowyard.net import client

    monkeypatch.setattr(client, "MAX_ANSWER_BYTES", 4)
    outcome, record = _run(_one_block(api, {"use": "http", "url": api + "/plain.bin"}), {})
    assert outcome.status == "error" and record.error["message"] == client.MESSAGES["too_big"]


def test_a_value_in_an_address_never_climbs_to_another_place(api, cleanup):
    """`{{ params.zone }}` of an item was "../../user": the step's credential went to another call of the service."""
    from flowyard.custom_steps import runtime

    for zone in ("../../user", "..", "a/../../b", "%2e%2e/%2E%2E/user"):
        outcome, record = _run(_step(api), {"operation": "purge", "zone": zone})
        assert outcome.status == "error" and record.error["message"] == runtime.CLIMBS and SEEN == [], zone
    outcome, _record = _run(_step(api), {"operation": "purge", "zone": "a..b"})
    assert outcome.status == "success" and SEEN[0]["path"] == "/zones/a..b/purge"


def test_a_field_whose_default_is_null_has_the_one_of_its_kind():
    """AIs write "default": null for a field without one: a switch with it could not be saved, a text gave null."""
    fields = [{"name": kind, "label": kind, "kind": kind, "default": None, **({"choices": ["a", "b"]} if kind == "choice" else {})}
              for kind in registry.DEFAULTS]
    data = {"format": 1, "id": "test.nulls", "version": "1.0.0", "name": "Nulls", "fields": fields, "operations": [
        {"name": "go", "label": "Go", "fields": list(registry.DEFAULTS), "blocks": [{"use": "items", "from": "{{ [params] }}"}]}]}
    step = registry.node_type(step_format.check(data))
    assert {param["name"]: param["default"] for param in step.params} == {**registry.DEFAULTS, "choice": "a"}


def test_paginate_with_a_script_says_the_next_page(api, cleanup):
    step = _pages_step(api, more="next", scripts={"next": "return answer.body.next && answer.body.next < 3 ? answer.body.next : null;"})
    outcome, record = _run_with(step, {}, None)
    assert outcome.status == "success", outcome.error_message
    assert [one["path"] for one in SEEN] == ["/pages?page=1", "/pages?page=2"]


def test_edgegrid_goes_over_https_only(api, cleanup):
    """Review of plan 61, M6: the tokens and a signed request that could be sent again never go in clear."""
    outcome, record = _run_with(_edge_step(api + "/papi/v1/groups"), {}, EDGE)
    assert outcome.status == "error" and SEEN == [] and "https" in record.error["message"]


def test_paginate_keeps_no_more_than_an_answer_may_hold(api, cleanup, monkeypatch):
    """Review of plan 61, M5a: up to 100 pages of large answers grew without a limit in the worker."""
    from flowyard.custom_steps import runtime

    monkeypatch.setattr(runtime, "MAX_COLLECTED", 60)  # three pages of the test API hold about 100
    outcome, record = _run_with(_pages_step(api), {}, None)
    assert outcome.status == "error" and "too much" in record.error["message"]


def test_each_paginate_starts_at_its_own_start_and_a_script_sees_the_page(api, cleanup):
    """Review of plan 61, M5b-d: a second paginate started where the first ended; a script of more had no page;
    start is worked out like the other keys."""
    data = {"format": 1, "id": "test.twice", "version": "1.0.0", "name": "Twice", "icon": "custom",
            "allowed": {"http": ["127.0.0.1"]}, "fields": [{"name": "first", "label": "First", "kind": "number"}],
            "scripts": {"next": "return page < 2 ? page + 1 : null;"},
            "operations": [{"name": "go", "label": "Go", "fields": ["first"], "blocks": [
                {"use": "http", "method": "GET", "url": api + "/pages?page={{ page }}"},
                {"use": "paginate", "start": "{{ params.first }}", "more": "next", "collect": "{{ answer.body['items'] }}",
                 "max": 5},
                {"use": "http", "method": "GET", "url": api + "/pages?page={{ page }}&again=1"},
                {"use": "paginate", "start": 1, "more": "next", "collect": "{{ answer.body['items'] }}", "max": 5}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    outcome, _record = _run_with(step, {"first": 1}, None)
    assert outcome.status == "success", outcome.error_message
    assert [one["path"] for one in SEEN] == ["/pages?page=1", "/pages?page=2", "/pages?page=1&again=1",
                                             "/pages?page=2&again=1"]


def test_a_number_of_a_custom_step_may_be_worked_out(api, cleanup):
    """Plan 96: the step's own expressions and scripts get a number, also from a text of the item, and may be sent one below zero."""
    data = {"format": 1, "id": "test.counts", "version": "1.0.0", "name": "Counts", "icon": "custom",
            "allowed": {"http": ["127.0.0.1"]}, "fields": [{"name": "ttl", "label": "Time to live", "kind": "number"}],
            "operations": [{"name": "go", "label": "Go", "fields": ["ttl"], "blocks": [
                {"use": "http", "method": "POST", "url": api + "/add", "body": {"ttl": "{{ params.ttl }}", "twice": "{{ params.ttl * 2 }}"}}]}]}
    step = registry.node_type(data)
    nodes.REGISTRY[step.type] = step
    outcome, _record = _run_with(step, {"ttl": "{{ '-300' }}"}, None)
    assert outcome.status == "success", outcome.error_message
    assert SEEN[-1]["body"] == {"ttl": -300, "twice": -600}
    outcome, record = _run_with(step, {"ttl": "{{ 'soon' }}"}, None)
    assert outcome.status == "error" and record.error["values"]["name_label"] == "Time to live"
    # one of another operation is not worked out: its field is not shown
    data["operations"].append({"name": "stop", "label": "Stop", "fields": [], "blocks": [{"use": "http", "method": "POST", "url": api + "/add", "body": {"ttl": "{{ params.ttl }}"}}]})
    other = registry.node_type({**data, "id": "test.counts2"})
    nodes.REGISTRY[other.type] = other
    outcome, record = _run_with(other, {"operation": "stop", "ttl": "{{ 'soon' }}"}, None)
    assert outcome.status == "success" and SEEN[-1]["body"] == {"ttl": None}, record.error
    [told] = [param for param in nodes.describe_one(step)["params"] if param["name"] == "ttl"]
    assert told["expression"] is True and told["signed"] is True
