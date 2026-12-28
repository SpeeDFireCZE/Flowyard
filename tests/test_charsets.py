# SPDX-License-Identifier: AGPL-3.0-or-later
"""The encoding of a text is its sender's word, a form's (Content-Type: multipart/form-data; charset=…), a mail's and an
answer's of a called server alike, and Flowyard decodes it. Python's decoder of punycode takes time by the square of the
text: 250 KB held the whole server for minutes, without signing in, at any address that reads a form (audit of 24. 12.
2026). Only encodings texts are written in are taken (flowyard/charsets.py)."""
from __future__ import annotations

import pytest

from tests._speed import slower


def body(text: bytes) -> bytes:
    return b'--x\r\nContent-Disposition: form-data; name="a"\r\n\r\n' + text + b"\r\n--x--\r\n"


def send(client, address, charset):
    return client.post(address, content=body(b"a-" + b"b" * 100), headers={
        "Content-Type": f"multipart/form-data; boundary=x; charset={charset}"})


@pytest.mark.parametrize("address", ["/login", "/approval/whatever", "/fill/whatever", "/form/anything",
                                     "/webhook/anything", "/webhook-test/anything", "/settings/log/app/rotation"])
@pytest.mark.parametrize("charset", ["punycode", '"PunyCode"', "idna", "unicode_escape", "undefined", "no-such-charset"])
def test_a_form_in_no_encoding_of_a_text_is_refused_unread(client, address, charset):
    answer = send(client, address, charset)
    assert answer.status_code == 415
    if address.startswith("/webhook"):  # another system reads it; a person gets a page
        assert answer.json() == {"error": "unsupported_charset"}


ODD = ["\xa0multipart/form-data", "\x85multipart/form-data", "multipart/form-data\xa0", "Multipart/Form-Data\t", "\x1cmultipart/form-data",
       '"multipart/form-data"', "multipart/form-data=x", "multipart/form-data,x", "x multipart/form-data"]


@pytest.mark.parametrize("address", ["/webhook/anything", "/form/anything", "/fill/whatever", "/login"])
@pytest.mark.parametrize("kind", ODD)
def test_no_way_of_writing_the_type_brings_such_a_form_in(client, address, kind):
    """The guard and the reader of a webhook read the type apart: with a no-break space before it the one saw no form and the
    other did, and one request stopped the server again."""
    answer = client.post(address, content=body(b"a-" + b"b" * 100), headers=[
        (b"Content-Type", f"{kind}; boundary=x; charset=punycode".encode("latin-1"))])
    assert answer.status_code == 415


def test_the_reader_of_a_form_takes_no_such_encoding_itself():
    """Whoever let the request through."""
    import asyncio

    from starlette.requests import Request

    from flowyard.web import call_bodies

    def asked(kind):
        async def receive():
            return {"type": "http.request", "body": body(b"9" * 400_000), "more_body": False}

        return Request({"type": "http", "method": "POST", "path": "/", "query_string": b"",
                        "headers": [(b"content-type", f"{kind}; boundary=x; charset=punycode".encode("latin-1"))]}, receive)

    for kind in ("multipart/form-data", *ODD):
        try:
            data, files = asyncio.run(asyncio.wait_for(call_bodies.read(asked(kind), 1000), 5))
        except call_bodies.Unreadable:
            continue
        assert data is None and len(files) == 1, kind  # a file of an odd type, not a form


@pytest.mark.parametrize("charset", ["utf-8", "UTF8", "us-ascii", "latin1", "windows-1250", "gbk"])
def test_the_encodings_of_texts_go_on(client, charset):
    assert send(client, "/login", charset).status_code == 403  # read: it has no token


def test_the_encodings_let_in_are_all_fast():
    import codecs
    import encodings
    import pkgutil
    import time

    from flowyard import charsets

    names = {codecs.lookup(name).name for _finder, name, _package in pkgutil.iter_modules(encodings.__path__)
             if name not in ("aliases", "mbcs", "oem")}
    let_in = {name for name in names if charsets.of_text(name)}
    assert names - let_in == {"punycode", "idna", "undefined", "unicode-escape", "raw-unicode-escape", "charmap",
                              "base64", "bz2", "hex", "quopri", "rot-13", "uu", "zlib"}
    for name in let_in:
        for text in (b"b" * 50_000, b"a-" + b"b" * 50_000, b"\xff" * 50_000, b"a." * 25_000):
            started = time.thread_time()  # the work alone: a busy machine lets a test wait
            text.decode(name, errors="replace")
            assert time.thread_time() - started < 0.2 * slower(), name


def test_a_mail_and_an_answer_in_punycode_are_read_at_once():
    """One mail of 320 KB from anybody took 7.6 s, in which nothing else of the server went on; 1 MB three minutes."""
    import time

    from flowyard.net import client
    from flowyard.nodes.services import mailitem

    text = b"a-" + b"b" * 300_000
    started = time.perf_counter()
    fields, _ = mailitem.read(b"From: a@example.com\r\nSubject: Hi\r\nContent-Type: text/plain; charset=punycode\r\n\r\n" + text)
    answer = client._decoded(text, "punycode")
    assert fields["text"] == answer == text.decode() and time.perf_counter() - started < 1.0 * slower()


@pytest.mark.parametrize(("charset", "codec"), [("iso-2022-jp", "iso2022_jp"), ("windows-1250", "cp1250"), ("utf-7", "utf-7"),
                                                ("gb2312", "gb2312"), ("no-such", "utf-8")])
def test_a_mail_is_read_in_the_encoding_it_names(charset, codec):
    from flowyard.nodes.services import mailitem

    text = {"iso-2022-jp": "日本語", "gb2312": "中文"}.get(charset, "Příloha")
    fields, _ = mailitem.read(f"From: a@example.com\r\nContent-Type: text/plain; charset={charset}\r\n\r\n".encode()
                              + text.encode(codec))
    assert fields["text"] == text
