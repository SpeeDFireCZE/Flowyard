# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 59, Task 3: how a custom step runs. Its operation's blocks in order: an http block sends through Flowyard's
guarded client, only to a host the step lists, signing in only when it says so; a script works in the Code step's
sandbox; items makes the items that go out. A step never sees a credential's values."""
from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard import nodes
from flowyard.credentials.runtime import Values
from flowyard.custom_steps import registry
from flowyard.engine import walk
from tests._engine import context, definition, edge, node

SEEN: list[dict] = []


class _Api(BaseHTTPRequestHandler):
    def _answer(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    other = ""  # the address of the same server on another host (127.0.0.2)

    def do_GET(self):  # noqa: N802 - the name http.server calls
        SEEN.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization"),
                     "host": self.server.server_address[0]})
        if self.path.startswith("/pages"):  # three pages, ?page=1..3 (plan 61)
            page = int(self.path.split("page=")[1].split("&")[0] or 0)
            self._answer({"items": [{"page": page, "n": n} for n in range(2)], "next": page + 1 if page < 3 else None})
            return
        if self.path.startswith("/hop"):  # sends the caller on to a host the step does not list
            self.send_response(302)
            self.send_header("Location", f"{_Api.other}/secret")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._answer({"result": [{"id": "z1", "name": "one"}, {"id": "z2", "name": "two"}], "success": True})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        SEEN.append({"method": "POST", "path": self.path, "auth": self.headers.get("Authorization"),
                     "body": json.loads(self.rfile.read(length) or b"null")})
        self._answer({"success": True, "id": "purge-1"})

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def api():
    servers = [ThreadingHTTPServer((host, 0), _Api) for host in ("127.0.0.1", "127.0.0.2")]
    for httpd in servers:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _Api.other = f"http://127.0.0.2:{servers[1].server_address[1]}"
    yield f"http://127.0.0.1:{servers[0].server_address[1]}"
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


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


def _run(step, params, credential=True, item=None):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", step.type, "Shop", params, 200), credentials={"auth": 5} if credential else {})],
                      [edge("m", "c")])
    records = []
    given = Values({"token": "s3cret"}, ["127.0.0.1"], "bearer", "Shop key")
    outcome = walk.run(flow, start_node_id="m", first_items=[item or {"json": {"who": "ada"}}],
                       context=context(allowed_hosts=["127.0.0.1", "127.0.0.2"], credential=lambda _chosen: given),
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


def _one_block(api, block, scripts=None):
    data = {"format": 1, "id": "test.probe", "version": "1.0.0", "name": "Probe", "icon": "custom",
            "allowed": {"http": ["127.0.0.1"]}, "fields": [],
            "operations": [{"name": "go", "label": "Go", "fields": [], "blocks": [block]}], "scripts": scripts or {}}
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


def test_paginate_stops_at_its_limit(api, cleanup):
    outcome, record = _run_with(_pages_step(api, more="{{ 1 }}", most=2), {}, None)
    assert outcome.status == "success", outcome.error_message
    assert len(SEEN) == 2 and len(record.outputs["main"]) == 4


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
