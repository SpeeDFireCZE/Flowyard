# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP Request's Authentication and Cryptography's Secret credential (spec
2026-11-29-flowyard-credentials-design.md; plan 21, Task 4): the values go where their type says, only to
an allowed host, never across a redirect to another host."""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard import definitions, nodes
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from tests._engine import context, definition, edge, node

SEEN: list[dict] = []


class _Echo(BaseHTTPRequestHandler):
    other = ""  # the address of the echo on another host (127.0.0.2)

    def do_GET(self):  # noqa: N802 - the name http.server calls
        SEEN.append({"path": self.path, "headers": {key.lower(): value for key, value in self.headers.items()}})
        if self.path.startswith("/refuse"):  # an answer that tells the token back, after a long text
            body = (self.path.split("pad=")[1] + " " + SEEN[-1]["headers"].get("authorization", "")).encode()
            self.send_response(401)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/hop"):
            self.send_response(302)
            self.send_header("Location", f"{_Echo.other}/echo")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(SEEN[-1]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def server():
    servers = [ThreadingHTTPServer((host, 0), _Echo) for host in ("127.0.0.1", "127.0.0.2")]
    for httpd in servers:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _Echo.other = f"http://127.0.0.2:{servers[1].server_address[1]}"
    yield servers[0].server_address[1]
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


def call(url, kind, values, hosts=("127.0.0.1",), environment="uat"):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("h", "httpRequest", "Call", {"url": url}, 200), credentials={"auth": 5})],
                      [edge("m", "h")])
    records = []
    given = Values(values, list(hosts), kind, "Service", environment)
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(allowed_hosts=["127.0.0.1", "127.0.0.2"], credential=lambda chosen: given),
                       on_step=records.append)
    return outcome, records[-1]


@pytest.mark.parametrize(("kind", "values", "where"), [
    ("bearer", {"token": "t0ken"}, ("authorization", "Bearer t0ken")),
    ("basic", {"user": "ada", "password": "pa55"}, ("authorization", "Basic " + base64.b64encode(b"ada:pa55").decode())),
    ("header", {"name": "X-Api-Key", "value": "k3y"}, ("x-api-key", "k3y")),
])
def test_each_type_goes_in_its_header(server, kind, values, where):
    outcome, record = call(f"http://127.0.0.1:{server}/echo", kind, values)
    assert outcome.status == "success", outcome.error_message
    assert SEEN[-1]["headers"][where[0]] == where[1]


def test_a_query_credential_goes_in_the_address(server):
    outcome, _record = call(f"http://127.0.0.1:{server}/echo?a=1", "query", {"name": "key", "value": "k3y"})
    assert outcome.status == "success" and SEEN[-1]["path"] == "/echo?a=1&key=k3y"


def test_a_host_not_allowed_gets_nothing(server):
    outcome, record = call(f"http://127.0.0.1:{server}/echo", "bearer", {"token": "t0ken"},
                           hosts=("api.example.com", "*.example.org"))
    assert (outcome.status, record.error["message"], record.error["values"]) == \
        ("error", "The credential “{name}” may not go to {host}: its hosts for UAT are {hosts}.",
         {"name": "Service", "host": "127.0.0.1", "hosts": "api.example.com, *.example.org"})
    assert SEEN == []


def test_no_hosts_says_where_to_fill_them_in(server):
    """The owner, 30. 11.: the list of hosts did not look required; a run without one says which environment's."""
    for environment, message in (("uat", "The credential “{name}” has no hosts for UAT: fill in where its values may "
                                          "go, such as {host}."),
                                 ("production", "The credential “{name}” has no hosts for production: fill in where "
                                                "its values may go, such as {host}.")):
        outcome, record = call(f"http://127.0.0.1:{server}/echo", "bearer", {"token": "t0ken"}, hosts=(),
                               environment=environment)
        assert (record.error["message"], record.error["values"]) == (message, {"name": "Service", "host": "127.0.0.1"})
    assert SEEN == []


def test_a_redirect_to_another_host_drops_the_values(server):
    outcome, _record = call(f"http://127.0.0.1:{server}/hop", "header", {"name": "X-Api-Key", "value": "k3y"})
    assert outcome.status == "success"
    assert SEEN[0]["headers"].get("x-api-key") == "k3y" and "x-api-key" not in SEEN[-1]["headers"]
    outcome, _record = call(f"http://127.0.0.1:{server}/hop", "header", {"name": "X-Api-Key", "value": "k3y"},
                            hosts=("127.0.0.1", "127.0.0.2"))
    assert SEEN[-1]["headers"].get("x-api-key") == "k3y"  # both allowed: it goes on


def test_hmac_with_a_secret_credential():
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("c", "crypto", "Sign", {"operation": "hmac", "value": "hello", "algorithm": "sha256",
                                                         "into": "sig"}, 200), credentials={"secret": 3})],
                      [edge("m", "c")])
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
             context=context(credential=lambda chosen: Values({"secret": "k3y"}, [], "secret", "Key")),
             on_step=records.append)
    assert records[-1].outputs["main"][0]["json"]["sig"] == hmac.new(b"k3y", b"hello", hashlib.sha256).hexdigest()


def test_the_check_knows_each_step_s_credentials():
    good = definition([node("m", "manualTrigger", "Start"),
                       dict(node("h", "httpRequest", "Call", {"url": "https://api.example.com"}, 200), credentials={"auth": 4})],
                      [edge("m", "h")])
    assert definitions.check(good, full=True) == ([], [])
    for bad in ({"auth": "4"}, {"auth": 0}, {"other": 4}, {"auth": True}):
        wrong = copy.deepcopy(good)
        wrong["nodes"][1]["credentials"] = bad
        errors, _ = definitions.check(wrong, full=False)
        assert [(problem.node_id, problem.message) for problem in errors] == [("h", "This value does not fit here.")], bad
    described = {step["type"]: step for step in nodes.describe()}
    assert described["httpRequest"]["credentials"] == [{"name": "auth", "label": "Authentication",
                                                        "types": ["header", "bearer", "basic", "query", "oauth2"]},
                                                       {"name": "secret", "label": "Secret for {{ secret }}",
                                                        "types": ["secret"]}]  # plan 80
    assert described["crypto"]["credentials"][0]["types"] == ["secret"]


def test_a_long_answer_is_masked_before_it_is_cut(server):
    """Review of plan 21: the snippet of a failed request was cut first, leaving a part of the token."""
    SEEN.clear()
    long = "x" * 185  # the cut at 200 falls inside the token: a part of it was left
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("h", "httpRequest", "Call", {"url": f"http://127.0.0.1:{server}/refuse?pad={long}",
                                                              "fail_on_status": True}, 200), credentials={"auth": 5})],
                      [edge("m", "h")])
    records = []
    given = Values({"token": "t0ken-that-is-long"}, ["127.0.0.1"], "bearer", "Service")
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
             context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: given), on_step=records.append)
    snippet = records[-1].error["values"]["snippet"]
    assert "t0k" not in snippet and "••••" in snippet
