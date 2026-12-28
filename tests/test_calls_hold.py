# SPDX-License-Identifier: AGPL-3.0-or-later
"""The calls of runs (audit of 24. 12. 2026, area A6): what a stranger's server answers never takes the server's memory
or time, a secret goes only where it may and as it is, and an answer is read as it is written."""
from __future__ import annotations

import gzip
import io
import json
import resource
import socket
import threading
import time
import zlib
from contextlib import contextmanager
from tests._speed import slower
from urllib.parse import parse_qsl, urlsplit

import pytest

from flowyard.credentials import runtime
from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.net import client
from flowyard.nodes import http_secret, steps
from flowyard.streams import Pieces
from tests._engine import MemoryFiles, context, definition, edge, node
from tests.fakes import odd
from tests.fakes.http import Handler, serving
from tests.fakes.tls import certificate, server_context

HERE = ["127.0.0.1", "127.0.0.2"]


class Script(Handler):
    """Answers each path with what `answers` has for it, (status, body, headers), and keeps what it was asked."""

    answers: dict = {}
    seen: list = []

    def _go(self):
        path = urlsplit(self.path).path
        self.seen.append({"method": self.command, "path": self.path, "headers": self.lowered(), "body": self.content()})
        status, body, headers = self.answers.get(path, (200, {"ok": True}, {}))
        self.answer(status, body, **{"kind": "application/json", **headers})

    do_GET = do_POST = do_HEAD = do_PUT = _go


@pytest.fixture
def script():
    Script.answers, Script.seen = {}, []
    with serving(Script) as host:
        Script.address = f"http://{host}"
        yield Script


def ask(url, method="GET", **more):
    kept = {"params": [], "headers": [], "timeout": 10, "allowed": HERE, **more}
    return client.send(method, url, **kept)


def run(params, *, credentials=None, values=None, item=None, files=None, settings=None, **more):
    """The outcome of one HTTP Request over one item, and its record."""
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("h", "httpRequest", "Call", params, 200, settings=settings), credentials=credentials or {})], [edge("m", "h")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[item or {"json": {}}],
                       context=context(files=files, allowed_hosts=HERE, credential=lambda _chosen: values, **more),
                       on_step=records.append)
    return outcome, records[-1]


def secret(value="p&w#1+2%41", hosts=("127.0.0.1",)):
    return {"credentials": {"secret": 9}, "values": Values({"secret": value}, list(hosts), "secret", "PFX")}


# --- how much an answer may take --------------------------------------------------------------------------------------

def _bomb(layers: int, megabytes: int) -> bytes:
    packed = gzip.compress(b"\0" * 2**20 * megabytes, 9)
    for _more in range(layers - 1):
        packed = gzip.compress(packed, 9)
    return packed


def _peak() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


@pytest.mark.parametrize("codings", ["gzip, gzip", "gzip,deflate, gzip", "deflate, gzip"])
def test_an_answer_packed_twice_is_not_unpacked(script, codings):
    """1.8 KB took 2 GB of the server's memory."""
    script.answers["/"] = (200, _bomb(2, 300), {"Content_Encoding": codings})
    before = _peak()
    with pytest.raises(client.RequestFailed) as failed:
        ask(script.address + "/")
    assert failed.value.kind == "packed" and _peak() - before < 100


def test_an_answer_packed_once_is_held_a_megabyte_at_a_time(script):
    script.answers["/"] = (200, _bomb(1, 400), {"Content_Encoding": "gzip"})
    before = _peak()
    with pytest.raises(client.RequestFailed) as failed:
        ask(script.address + "/")
    assert failed.value.kind == "too_big" and _peak() - before < 60
    pieces = []
    ask(script.address + "/", form="file", to_file=lambda stream, *_: pieces.extend(iter(lambda: stream.read(2**20), b"")))
    assert sum(map(len, pieces)) == 400 * 2**20 and max(map(len, pieces)) == 2**20


@pytest.mark.parametrize(("coding", "pack"), [
    ("gzip", gzip.compress), ("x-gzip", gzip.compress), ("deflate", zlib.compress),
    ("deflate", lambda data: zlib.compress(data, wbits=-15)), ("GZIP", gzip.compress), ("identity", bytes), ("", bytes)])
def test_every_way_an_answer_is_packed_reads_as_before(script, coding, pack):
    data = {"text": "x" * 3_000_000, "end": True}
    script.answers["/"] = (200, pack(json.dumps(data).encode()), {"Content_Encoding": coding})
    assert ask(script.address + "/").body == data


def test_a_gz_file_an_older_server_calls_packed_stays_the_file_it_is(script):
    """AddEncoding x-gzip .gz: it came unpacked, still called export.csv.gz, and Gunzip said it is no archive."""
    packed = gzip.compress(b"a;b\n1;2\n")
    script.answers["/export.csv.gz"] = (200, packed, {"kind": "application/octet-stream", "Content_Encoding": "x-gzip"})
    files = MemoryFiles()
    outcome, record = run({"url": script.address + "/export.csv.gz"}, files=files)
    made = record.outputs["main"][0]["binary"]["file"]
    assert outcome.status == "success" and made["name"] == "export.csv.gz" and files.files[made["id"]] == packed


def test_an_answer_that_is_not_what_it_says_fails_in_words(script):
    script.answers["/"] = (200, b"no gzip at all", {"Content_Encoding": "gzip"})
    with pytest.raises(client.RequestFailed) as failed:
        ask(script.address + "/")
    assert failed.value.kind == "failed" and "DecodingError" in failed.value.values["detail"]


def test_a_file_in_small_pieces_is_not_copied_for_each_of_them():
    stream = Pieces(iter([b"0123456789abcdef"] * 131_072))  # 2 MB as a server sends an export, line by line
    began, size = time.process_time(), 0
    while piece := stream.read(2**20):
        size += len(piece)
    assert size == 2**21 and time.process_time() - began < 0.5 * slower()  # 4.6 s


# --- how long ----------------------------------------------------------------------------------------------------------

@contextmanager
def dripping(head: bytes):
    """A server that sends `head`, then a byte each tenth of a second without end."""
    server = socket.create_server(("127.0.0.1", 0))
    over = threading.Event()

    def serve():
        while not over.is_set():
            try:
                taken, _ = server.accept()
            except OSError:
                return
            with taken:
                taken.recv(65536)
                try:
                    taken.sendall(head)
                    while not over.wait(0.1):
                        taken.sendall(b"x")
                except OSError:
                    continue

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.getsockname()[1]}/"
    finally:
        over.set()
        server.close()


@pytest.mark.parametrize("status", [200, 500])
def test_an_answer_byte_by_byte_ends_with_its_time(status):
    with dripping(b"HTTP/1.1 %d X\r\nContent-Length: 1000000\r\n\r\n" % status) as url:
        began = time.monotonic()
        outcome, record = run({"url": url, "timeout_seconds": 1})
    assert outcome.status == "error" and record.error["message"] == client.MESSAGES["timeout"]
    assert time.monotonic() - began < 4 * slower()


@pytest.mark.parametrize("head", [b"HTTP/1.1 200 OK\r\nContent-Length: 1000000\r\n\r\n", b"HTTP/1.1 200 OK\r\nX-Slow: "])
def test_cancel_ends_a_call_that_waits(head):
    """It went on until the call's own time limit, up to five minutes."""
    with dripping(head) as url:
        began = time.monotonic()
        outcome, _record = run({"url": url, "timeout_seconds": 60}, cancelled=lambda: time.monotonic() - began > 1)
    assert outcome.status == "canceled" and time.monotonic() - began < 8 * slower()


def _reads_no_more(connection):
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    connection.recv(100)
    time.sleep(20)


@pytest.mark.parametrize("where", ["connecting", "TLS", "sending"])
def test_cancel_ends_a_call_wherever_it_waits(where):
    """Only the wait for an answer looked whether the run was cancelled (review of the audit's changes)."""
    full = socket.socket()
    full.bind(("127.0.0.1", 0))
    full.listen(0)
    waiting = [socket.socket() for _ in range(4)]
    for one in waiting:  # they fill its backlog: the next one is not answered, as by a firewall
        one.setblocking(False)
        one.connect_ex(full.getsockname())
    began = time.monotonic()
    with odd.listening(_reads_no_more if where == "sending" else odd.silent) as port:
        params = {"connecting": {"url": f"http://127.0.0.1:{full.getsockname()[1]}/"}, "TLS": {"url": f"https://127.0.0.1:{port}/"},
                  "sending": {"url": f"http://127.0.0.1:{port}/", "method": "POST", "body": {"x": "y" * 9_000_000}}}[where]
        outcome, _record = run({**params, "timeout_seconds": 60}, cancelled=lambda: time.monotonic() - began > 0.5)
    for one in (full, *waiting):
        one.close()
    assert outcome.status == "canceled" and time.monotonic() - began < 6 * slower()


@pytest.mark.parametrize("goes_on", [True, False])
def test_an_upload_takes_as_long_as_its_pieces_go(goes_on):
    """The step's time covered the sending too: a file over a slow line failed in the middle, each time anew (review of the
    audit's changes). A server that reads no more still ends it."""
    def slow(connection):
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
        head = b""
        while b"\r\n\r\n" not in head:
            head += connection.recv(1)
        left, began = 6 * 2**20, time.monotonic()
        while left > 0 and (goes_on or left > 3 * 2**20):
            left -= len(connection.recv(65536))
            time.sleep(max(0, (6 * 2**20 - left) / 3 / 2**20 - (time.monotonic() - began)))  # 3 MB a second
        if goes_on:
            connection.sendall(b"HTTP/1.1 201 Created\r\nContent-Length: 0\r\n\r\n")
        else:
            time.sleep(20)

    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"x" * 6 * 2**20), "backup.zip", "application/zip")
    began = time.monotonic()
    with odd.listening(slow) as port:
        outcome, record = run({"method": "PUT", "url": f"http://127.0.0.1:{port}/", "send_file": "data", "timeout_seconds": 1},
                              files=files, item={"json": {}, "binary": {"data": ref.to_json()}})
    assert outcome.status == ("success" if goes_on else "error") and time.monotonic() - began < 8 * slower()
    assert goes_on or record.error["message"] == client.MESSAGES["timeout"]


# --- where a secret goes, and how -------------------------------------------------------------------------------------

def test_a_secret_in_the_address_goes_whole(script):
    """Of the password "p&w#1+2%41" the server got "p"."""
    outcome, _record = run({"url": script.address + "/?pwd={{ secret }}&x=1", "query": [{"name": "again", "value": "{{ secret }}"}]},
                           **secret())
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert parse_qsl(urlsplit(script.seen[0]["path"]).query) == [("pwd", "p&w#1+2%41"), ("x", "1"), ("again", "p&w#1+2%41")]


@pytest.mark.parametrize("written", [
    "{{ secret | urlencode }}", "{{ secret | trim }}", "{{ 'a:' ~ secret }}", "{{ secret if json else 'none' }}", "{{ [secret]|join(':') }}",
    "{{ {'prod': secret}.prod }}", "{{ 'a:P'|replace('P', secret) }}", "{{ 'a:{}'.format(secret) }}", "{{ json.nothing|default(secret) }}"])
def test_a_filter_never_sends_the_mark_in_place_of_the_secret(script, written):
    outcome, record = run({"url": script.address + "/", "method": "POST", "body": {"p": written}}, item={"json": {"secret": 1}}, **secret())
    assert outcome.status == "success", record.error
    assert json.loads(script.seen[0]["body"])["p"].removeprefix("a:") == "p&w#1+2%41"


@pytest.mark.parametrize("written", [
    "{{ secret[:4] }}", "{{ secret|int }}", "{{ secret|reverse }}", "{{ secret|upper }}", "{{ secret|replace('5', 'x') }}",
    "{{ secret|list|join(' ') }}", "{{ ('a:' ~ secret)[2:] }}", "{{ secret.encode().hex() }}", "{{ regex_replace(secret, '1', '2') }}"])
def test_a_secret_that_is_changed_is_said_and_never_sent(script, written):
    """Digits of the mark went as the password, and the step was green (review of the audit's changes)."""
    outcome, record = run({"url": script.address + "/", "method": "POST", "body": {"p": written}}, **secret())
    assert outcome.status == "error" and record.error["message"] == http_secret.CHANGED and not script.seen
    outcome, record = run({"url": script.address + "/", "method": "POST", "body": {"p": written}},
                          settings={"retry": {"max": 1, "wait_seconds": 1}}, **secret())  # nor when it is tried again
    assert record.error["message"] == http_secret.CHANGED and not script.seen
    outcome, _record = run({"url": script.address + "/", "method": "POST", "body": {"p": "{{ json.secret|upper }}"}},
                           item={"json": {"secret": "mine"}}, **secret())
    assert outcome.status == "success" and json.loads(script.seen[0]["body"]) == {"p": "MINE"}


@pytest.mark.parametrize("kept", ["aB+c/9=", "aB%2Bc%2F9%3D"])
def test_a_key_kept_encoded_goes_once_encoded(script, kept):
    """The only way a key with + or & in it went before was to keep it encoded: encoded once more, the service said 401."""
    outcome, _record = run({"url": script.address + "/?key={{ secret }}"}, **secret(kept))
    assert outcome.status == "success" and script.seen[0]["path"] == "/?key=aB%2Bc%2F9%3D"


@pytest.mark.parametrize("text", ["Dear {# name #}, your client_secret is ready {% if x %}", "<style>.secret{#fff}</style>", 'the secret "{{%22a%22"}'])
def test_a_text_that_only_speaks_of_a_secret_is_sent_as_it_is(script, text):
    """It was read as a template, though it is none, and the step broke with an error of Python."""
    outcome, record = run({"url": script.address + "/x", "method": "POST", "headers": [{"name": "X-Key", "value": "{{ secret }}"}],
                           "body": {"text": text}}, **secret("pa55word"))
    if "{{" in text:
        assert outcome.status == "error" and "Syntax error" in str(record.error["values"]) and script.seen == []
    else:
        assert outcome.status == "success" and json.loads(script.seen[0]["body"]) == {"text": text}
        assert script.seen[0]["headers"]["x-key"] == "pa55word"


def test_a_secret_never_goes_on_in_clear(script, tmp_path):
    cert = certificate(tmp_path, "localhost")
    context_ = server_context(*cert)

    class Down(Handler):
        def do_POST(self):
            self.content()
            self.answer(307, Location=script.address + "/x")

    with serving(Down, wrap=lambda sock: context_.wrap_socket(sock, server_side=True)) as host:
        outcome, record = run({"url": f"https://{host}/", "method": "POST", "ignore_certificate": True,
                               "headers": [{"name": "X-Key", "value": "{{ secret }}"}], "body": {"p": "{{ secret }}"}},
                              **secret("pfx-pa55word"))
        assert outcome.status == "error" and record.error["message"] == client.MESSAGES["not_listed"]
        assert record.error["values"]["address"] == "http://127.0.0.1" and script.seen == []
        token = Values({"token": "bearer-t0ken"}, ["127.0.0.1"], "bearer", "Token")
        outcome, _record = run({"url": f"https://{host}/", "method": "POST", "ignore_certificate": True},
                               credentials={"auth": 5}, values=token)
    assert outcome.status == "success" and "authorization" not in script.seen[0]["headers"]


@pytest.mark.parametrize("address", ["http://[::1/", "http://exa mple.com/", "http:///x", "", None, "http://a.corp.test%/"])
@pytest.mark.parametrize("kind", ["auth", "secret"])
def test_an_address_nobody_can_read_takes_no_credential_and_says_so(address, kind):
    """http://[::1/ was "The step broke unexpectedly"."""
    values = Values({"token": "t0ken", "secret": "t0ken"}, ["a.corp.test"], "bearer" if kind == "auth" else "secret", "Token")
    params = {"url": address, "headers": [{"name": "X", "value": "{{ secret }}"}] if kind == "secret" else []}
    _outcome, record = run(params, credentials={kind: 5}, values=values)
    assert record.error["message"] == runtime.NOT_ITS_HOST["uat"]


def test_a_cookie_typed_by_hand_stays_with_its_server(script):
    script.answers["/orders"] = (307, b"", {"Location": "/orders/"})
    script.answers["/away"] = (307, b"", {"Location": script.address.replace("127.0.0.1", "localhost") + "/x"})
    script.answers["/set"] = (302, b"", {"Location": "/then", "Set_Cookie": "b=new; Path=/"})
    typed = [("Cookie", "a=1; b=old")]
    ask(script.address + "/orders", "POST", headers=typed, json_body={})
    assert [one["headers"].get("cookie") for one in script.seen] == ["a=1; b=old", "a=1; b=old"]
    script.seen.clear()
    ask(script.address + "/set", headers=typed)
    assert sorted(script.seen[1]["headers"]["cookie"].split("; ")) == ["a=1", "b=new"]
    script.seen.clear()
    ask(script.address + "/away", headers=typed, allowed=[*HERE, "localhost"])
    assert [one["headers"].get("cookie") for one in script.seen] == ["a=1; b=old", None]


# --- what is sent -------------------------------------------------------------------------------------------------------

def test_a_get_sends_the_body_its_window_shows(script):
    outcome, _record = run({"url": script.address + "/_search", "body": {"query": "x"}})
    assert outcome.status == "success" and json.loads(script.seen[0]["body"]) == {"query": "x"}
    run({"url": script.address + "/_search"})
    assert script.seen[1]["body"] == b"" and "content-type" not in script.seen[1]["headers"]


def test_a_head_gives_the_answer_s_headers(script):
    script.answers["/a.png"] = (200, b"\x89PNG", {"kind": "image/png"})
    params = next(param for param in steps.HttpRequest.params if param["name"] == "method")
    assert "HEAD" in params["choices"]
    outcome, record = run({"url": script.address + "/a.png", "method": "HEAD"})
    made = record.outputs["main"][0]
    assert outcome.status == "success" and made["json"]["headers"]["content-type"] == "image/png" and "binary" not in made


@pytest.mark.parametrize("body", ['{"a": 1}', [{"a": 1}], 5])
@pytest.mark.parametrize("sent", ["", "file"])
def test_a_form_of_no_fields_says_so(script, body, sent):
    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"x"), "a.txt", "text/plain")
    outcome, record = run({"url": script.address + "/", "method": "POST", "send_as": "form", "body": body, "send_file": sent},
                          item={"json": {}, "binary": {"file": ref.to_json()}}, files=files)
    assert outcome.status == "error" and record.error["message"] == steps.NO_FORM and script.seen == []


# --- what is read -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("said", "name"), [
    ("attachment; filename*=UTF-8''P%C5%99ehled%202026.pdf", "Přehled 2026.pdf"),
    ("attachment; filename=\"Prehled.pdf\"; filename*=UTF-8''P%C5%99ehled.pdf", "Přehled.pdf"),
    ("attachment; filename*=windows-1250''P%F8ehled.pdf", "Přehled.pdf"),
    ('attachment; filename="report; final.pdf"', "report; final.pdf"), ('attachment; FileName = "ok.pdf"', "ok.pdf"),
    ('attachment, filename="a.pdf"', "a.pdf"), ('Inline , filename="b, c.pdf"', "b, c.pdf"),
    ('attachment; filename="a\\"b.pdf"', 'a"b.pdf'), ("attachment; filename=plain.pdf", "plain.pdf"),
    ("attachment; filename*=punycode''a%2Db.pdf", "a-b.pdf"), ("attachment", "export.php"), ('attachment; filename=""', "export.php"),
    ("", "export.php")])
def test_a_file_has_the_name_its_server_gives(script, said, name):
    names = []
    script.answers["/export.php"] = (200, b"%PDF-1.4", {"kind": "application/pdf", "Content_Disposition": said})
    ask(script.address + "/export.php", to_file=lambda _stream, given, _kind: names.append(given))
    assert names == [name]


def test_a_long_name_of_a_file_takes_no_time(script):
    script.answers["/x"] = (200, b"%PDF", {"kind": "application/pdf", "Content_Disposition": 'attachment; filename="' + ";" * 60_000})
    began = time.process_time()
    ask(script.address + "/x", to_file=lambda *_: None)
    assert time.process_time() - began < 1 * slower()


CZECH = {"name": "Příliš žluťoučký"}


@pytest.mark.parametrize(("kind", "encoding"), [
    ("application/json; charset=windows-1250", "windows-1250"), ("application/json; charset=iso-8859-2", "iso-8859-2"),
    ("text/json", "utf-8"), ("application/x-json", "utf-8"), ("application/problem+json", "utf-8"),
    ("application/json; charset=nonsense", "utf-8"), ("application/json; charset=us-ascii", "utf-8"),
    ("application/json", "utf-8-sig"), ("application/json; charset=utf-16", "utf-16")])
@pytest.mark.parametrize("form", ["auto", "json"])
def test_json_is_data_in_every_dress(script, kind, encoding, form):
    script.answers["/"] = (200, json.dumps(CZECH, ensure_ascii=False).encode(encoding), {"kind": kind})
    assert ask(script.address + "/", form=form).body == CZECH


def test_the_mark_of_a_call_is_not_to_be_guessed():
    assert http_secret.mark() != http_secret.mark() and len(http_secret.mark()) >= 36


def test_an_answer_with_half_of_an_emoji_is_data(script):
    """A text cut in two by a program that counts as JavaScript does."""
    script.answers = {"/cut": (200, rb'{"text": "cut \ud83d", "whole": "\ud83d\ude00"}', {})}
    assert ask(f"{script.address}/cut").body == {"text": "cut �", "whole": "😀"}
