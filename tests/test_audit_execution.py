# SPDX-License-Identifier: AGPL-3.0-or-later
"""The security audit of 5. 12. 2026, part 3 (execution and the outside world): each finding pinned by a test."""
from __future__ import annotations

import io

import pytest

from flowyard import webhook_auth
from flowyard.web import webhooks
from tests.test_respond_step import _respond
from tests.test_webhook_auth import _signed, credential, hooked
from tests.test_webhooks import deploy, runs
from tests._world import build


@pytest.fixture
def world(client):
    people, ids = build(client.app.state.database)
    return client, people, ids


# --- I1: an answer's headers act on that answer only ---------------------------------------------------------------

REACH_BEYOND = ["NEL", "Report-To", "Reporting-Endpoints", "Alt-Svc", "Link", "Refresh", "Service-Worker-Allowed",
                "X-Accel-Redirect", "X-Accel-Buffering", "X-Sendfile", "X-Lighttpd-Send-File", "Accept-CH",
                "Critical-CH", "Content-Security-Policy-Report-Only", "Origin-Agent-Cluster", "SourceMap",
                "X-SourceMap", "Upgrade", "Trailer", "Keep-Alive", "Sec-Anything", "Proxy-Authenticate",
                "Cross-Origin-Anything", "Public-Key-Pins", "Expect-CT", "Speculation-Rules", "Document-Policy"]


def _kept(headers):
    answers = []
    _respond({"code": 200, "body": "empty", "headers": [{"name": name, "value": value} for name, value in headers]},
             answers)
    return [name for name, _value in answers[0]["headers"]]


def test_headers_that_reach_beyond_the_answer_are_left_out():
    assert _kept([(name, "x") for name in REACH_BEYOND]) == []
    stay = ["X-Order", "Location", "Cache-Control", "Access-Control-Allow-Origin", "Content-Disposition", "ETag",
            "WWW-Authenticate", "Retry-After", "My-Own-Header"]
    assert _kept([(name, "x") for name in stay]) == stay


@pytest.mark.parametrize("kind", ["text/javascript", "application/javascript; charset=utf-8", "TEXT/JavaScript",
                                  "application/x-javascript", "text/ecmascript", "application/wasm",
                                  "text/jscript", "text/livescript", "module/javascript"])
def test_an_answer_is_never_a_script_of_flowyard_s_origin(kind):
    assert _kept([("Content-Type", kind)]) == []


def test_other_kinds_of_content_stay():
    for kind in ("text/html; charset=utf-8", "application/xml", "text/csv", "application/json", "image/png"):
        assert _kept([("Content-Type", kind)]) == ["Content-Type"]


# --- I2: a body is never held in memory before its signature is checked ---------------------------------------------

def test_a_signature_is_checked_over_a_body_on_disk():
    body = b"x" * (3 * 2**20)
    values, params = {"secret": "k"}, {}
    headers = {"X-Signature-256": _signed("k", body)}
    assert webhook_auth.signature_ok(values, params, headers, io.BytesIO(body))
    assert not webhook_auth.signature_ok(values, params, headers, io.BytesIO(body[:-1]))
    assert webhook_auth.signature_ok(values, params, headers, body)  # bytes still


def test_a_big_signed_form_goes_through_a_file_not_memory(world, monkeypatch):
    client, people, ids = world
    made = credential(client, people, ids, "secret", {"secret": "k"})
    deploy(client, people, ids, hooked("hmac", "signature", made))
    spooled = []
    real = webhooks.tempfile.SpooledTemporaryFile

    def spool(*args, **kwargs):
        spooled.append(kwargs.get("max_size"))
        return real(*args, **kwargs)

    monkeypatch.setattr(webhooks.tempfile, "SpooledTemporaryFile", spool)
    boundary = "b0undary"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"note\"\r\n\r\nhello\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"scan\"; filename=\"a.bin\"\r\n"
            "Content-Type: application/octet-stream\r\n\r\n").encode() + b"z" * (3 * 2**20) + \
        f"\r\n--{boundary}--\r\n".encode()
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    unsigned = client.post("/webhook/orders/new", content=body, headers={**headers, "X-Signature-256": "00"})
    assert unsigned.status_code == 401 and runs(client) == []
    signed = client.post("/webhook/orders/new", content=body,
                         headers={**headers, "X-Signature-256": _signed("k", body)})
    assert signed.status_code == 202 and len(runs(client)) == 1
    assert spooled and all(size == webhooks.MAX_BODY for size in spooled)  # past 2 MB the body is on disk


def test_a_call_without_its_signature_header_is_refused_before_its_body_is_read(world, monkeypatch):
    client, people, ids = world
    made = credential(client, people, ids, "secret", {"secret": "k"})
    deploy(client, people, ids, hooked("hmac", "signature", made))

    async def never(request, cap):
        raise AssertionError("the body was read")

    monkeypatch.setattr(webhooks, "_raw_body", never)
    answer = client.post("/webhook/orders/new", content=b"{}", headers={"Content-Type": "application/json"})
    assert answer.status_code == 401
