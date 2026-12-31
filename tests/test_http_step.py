# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP Request (design of runs, B6, B12; plan 12, Task 4) against a local test server, which the
tests allow as an internal host: answers as data, text or a file, error codes, caps, files sent,
and the guard."""
from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard.engine import walk
from flowyard.files import FileTooLarge
from flowyard.net import client, guard
from flowyard.nodes import base, steps
from tests._engine import MemoryFiles, context, definition, edge, node
from tests.fakes.http import Handler, serving

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4


class _Server(BaseHTTPRequestHandler):
    def _answer(self, status, body, kind, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - the name http.server calls
        path = self.path.split("?")[0]
        if path == "/json":
            self._answer(200, json.dumps({"query": self.path.partition("?")[2]}).encode(), "application/json")
        elif path == "/text":
            self._answer(200, "ahoj".encode(), "text/plain; charset=utf-8")
        elif path == "/files/picture.png":
            self._answer(200, PNG, "image/png")
        elif path == "/missing":
            self._answer(404, b"not here", "text/plain")
        elif path == "/big":
            self._answer(200, b"x" * (10 * 2**20 + 1), "text/plain")
        elif path == "/cookie":
            self._answer(200, b"{}", "application/json", [("Set-Cookie", "session=secret"), ("X-Fine", "yes")])
        elif path == "/inside":
            self._answer(302, b"", "text/plain", [("Location", "http://10.0.0.1/")])
        elif path == "/odd-charset":
            self._answer(200, "ahoj".encode(), "text/plain; charset=nonsense")
        elif path == "/missing-picture":
            self._answer(404, PNG, "image/png")

    def do_POST(self):  # noqa: N802
        content = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/moved":
            self._answer(307, b"", "text/plain", [("Location", "/upload")])
            return
        self._answer(200, json.dumps({"type": self.headers.get("Content-Type"), "size": len(content),
                                      "has_picture": PNG in content, "named": b'filename="picture.png"' in content}
                                     ).encode(), "application/json")

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url, first=None, files=None, allowed=("127.0.0.1",), **params):
    flow = definition([node("m", "manualTrigger", "Start"), node("h", "httpRequest", "Call", {"url": url, **params}, 200)],
                      [edge("m", "h")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=first or [{"json": {"q": "cats"}}],
                       context=context(files=files, allowed_hosts=list(allowed)), on_step=records.append)
    return outcome, records[-1]


def test_a_json_answer_is_data_and_expressions_reach_the_url(server):
    outcome, record = call(server + "/json?q={{ json.q }}")
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    answer = record.outputs["main"][0]
    assert answer["json"]["status"] == 200 and answer["json"]["body"] == {"query": "q=cats"}
    assert not answer.get("binary")


def test_text_is_text_and_a_picture_becomes_a_file(server):
    files = MemoryFiles()
    _outcome, record = call(server + "/text")
    assert record.outputs["main"][0]["json"]["body"] == "ahoj"
    _outcome, record = call(server + "/files/picture.png", files=files)
    answer = record.outputs["main"][0]
    ref = answer["binary"]["file"]
    assert (ref["name"], ref["mime"], ref["size"]) == ("picture.png", "image/png", len(PNG))
    assert files.files[ref["id"]] == PNG and answer["json"]["body"] is None


def test_the_answer_can_be_asked_for_as_a_file_or_as_json(server):
    files = MemoryFiles()
    _outcome, record = call(server + "/text", files=files, response="file")
    assert files.files[record.outputs["main"][0]["binary"]["file"]["id"]] == b"ahoj"
    outcome, record = call(server + "/text", response="json")
    assert (outcome.status, outcome.error_message) == ("error", client.MESSAGES["not_json"])


def test_an_error_code_fails_the_item_unless_told_otherwise(server):
    outcome, record = call(server + "/missing")
    assert (outcome.status, outcome.error_message, outcome.error_values["status"]) == ("error", steps.HTTP_STATUS, 404)
    outcome, record = call(server + "/missing", fail_on_status=False)
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["status"] == 404


def test_an_answer_over_10_mb_fails_unless_it_is_a_file(server):
    outcome, _record = call(server + "/big")
    assert (outcome.status, outcome.error_message) == ("error", client.MESSAGES["too_big"])
    outcome, record = call(server + "/big", response="file")
    assert outcome.status == "success" and record.outputs["main"][0]["binary"]["file"]["size"] == 10 * 2**20 + 1


def test_a_file_over_its_cap_fails_the_item(server):
    class Full(MemoryFiles):
        def save(self, stream, name, mime):
            raise FileTooLarge(1000)

    outcome, _record = call(server + "/files/picture.png", files=Full())
    assert (outcome.status, outcome.error_message) == ("error", base.FILE_TOO_LARGE)


@pytest.mark.parametrize(("send_as", "expected"), [("body", {"type": "image/png", "has_picture": True, "named": False}),
                                                   ("form", {"has_picture": True, "named": True})])
def test_a_file_of_the_item_is_sent_as_the_body_or_a_form_part(server, send_as, expected):
    files = MemoryFiles()
    ref = files.save(io.BytesIO(PNG), "picture.png", "image/png")
    first = [{"json": {}, "binary": {"doc": ref.to_json()}}]
    outcome, record = call(server + "/upload", first=first, files=files, method="POST", send_file="doc", send_as=send_as)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    body = record.outputs["main"][0]["json"]["body"]
    assert {key: body[key] for key in expected} == expected
    if send_as == "form":
        assert body["type"].startswith("multipart/form-data")
    outcome, _record = call(server + "/upload", first=[{"json": {}}], method="POST", send_file="doc")
    assert (outcome.status, outcome.error_message) == ("error", base.NO_FILE)


def test_a_cookie_the_answer_sets_is_never_stored(server):
    _outcome, record = call(server + "/cookie")
    headers = record.outputs["main"][0]["json"]["headers"]
    assert "set-cookie" not in headers and headers["x-fine"] == "yes"


@pytest.mark.parametrize("path", ["http://10.0.0.1/", "http://169.254.169.254/latest/meta-data/", "/inside"])
def test_an_internal_address_is_refused_also_after_a_redirect(server, path):
    outcome, _record = call(path if path.startswith("http") else server + path)
    assert (outcome.status, outcome.error_message) == ("error", client.MESSAGES["blocked"])
    assert outcome.error_values["refused_said"] == guard.BLOCKED


@pytest.mark.parametrize("url", ["ftp://x.test/file", "file:///etc/passwd", "http://", "http://bad host/", "{{ json.nothing }}"])
def test_only_http_addresses(url):
    outcome, _record = call(url)
    assert (outcome.status, outcome.error_message) == ("error", client.MESSAGES["bad_url"])


def test_the_local_server_is_blocked_without_the_allow_list(server):
    outcome, _record = call(server + "/json", allowed=())
    assert (outcome.status, outcome.error_message) == ("error", client.MESSAGES["blocked"])


def test_the_url_s_own_query_stays_as_typed(server):
    """Review of plan 12, M6: ?flag became ?flag=, %20 became +."""
    _outcome, record = call(server + "/json?flag&x=a%20b;c")
    assert record.outputs["main"][0]["json"]["body"] == {"query": "flag&x=a%20b;c"}
    _outcome, record = call(server + "/json?flag", query=[{"name": "q", "value": "1 2"}])
    assert record.outputs["main"][0]["json"]["body"] == {"query": "flag&q=1+2"}


def test_a_file_sent_as_the_body_follows_a_307_whole(server):
    """Review of plan 12, M7: the file was read from its end on the second hop."""
    files = MemoryFiles()
    ref = files.save(io.BytesIO(PNG), "picture.png", "image/png")
    outcome, record = call(server + "/moved", first=[{"json": {}, "binary": {"doc": ref.to_json()}}], files=files,
                           method="POST", send_file="doc")
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert record.outputs["main"][0]["json"]["body"]["has_picture"] is True


def test_an_unknown_charset_is_read_as_utf_8(server):
    outcome, record = call(server + "/odd-charset")
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["body"] == "ahoj"


def test_an_error_code_keeps_no_file(server):
    files = MemoryFiles()
    outcome, _record = call(server + "/missing-picture", files=files)
    assert (outcome.status, outcome.error_message, files.files) == ("error", steps.HTTP_STATUS, {})



# --- the body as the items (plan 89, D1) ------------------------------------------------------------------------------

def _given(answer, kind="application/json", **params):
    """The items the call gives for an answer."""
    class Answers(Handler):
        def do_GET(self):  # noqa: N802
            self.answer(200, answer, kind)

    files = MemoryFiles()
    with serving(Answers) as host:
        outcome, record = call(f"http://{host}/", files=files, **params)
    assert outcome.status == "success", record.error
    return record.outputs["main"]


@pytest.mark.parametrize(("answer", "items"), [
    (b'{"id": 1}', [{"id": 1}]), (b'[{"id": 1}, {"id": 2}]', [{"id": 1}, {"id": 2}]), (b"[1, null, [2]]", [{"data": 1}, {"data": None}, {"data": [2]}]),
    (b"[]", []), (b"5", [{"data": 5}]), (b"null", [{}]), (b"", [{}])])
def test_the_body_is_the_items_when_asked(answer, items):
    """An item for each element of a list: Sort, Merge or a database behind the call work with the data themselves."""
    assert [item["json"] for item in _given(answer, give="body")] == items
    assert [set(item["json"]) for item in _given(answer)] == [{"status", "headers", "body"}]


def test_a_text_that_answers_is_the_words_alone():
    """A server says "OK" and the end of a line; what is in JSON is data, and stays (plan 95)."""
    for sent, body in ((b"OK\n", "OK"), (b" a b\n1 2 \r\n", " a b\n1 2"), (b"\n", ""), (b"<p>x</p>\n", "<p>x</p>")):
        assert _given(sent, "text/plain")[0]["json"]["body"] == body and _given(sent, "text/plain", give="body")[0]["json"] == ({"data": body} if body else {})
    assert _given(b'{"a": "x\\n"}')[0]["json"]["body"] == {"a": "x\n"} and _given(b'" x\\n"')[0]["json"]["body"] == " x\n"


def test_a_text_and_a_file_when_the_body_is_asked():
    assert [item["json"] for item in _given(b"plain words", "text/plain", give="body")] == [{"data": "plain words"}]
    [item] = _given(PNG, "image/png", give="body")
    assert item["json"] == {} and item["binary"]["file"]["size"] == len(PNG)
