# SPDX-License-Identifier: AGPL-3.0-or-later
"""A service that repeats all it was sent (its address, headers and body) in whatever words it refuses with: a debugging
proxy, an error page, a library's own message. No part of a credential's value may be in what the run keeps, its page, the
API, the log or the audit; for each step that calls a service over HTTP, with each kind of credential it takes."""
from __future__ import annotations

import base64
import html
import json
import logging
from urllib.parse import quote, quote_plus

import httpx
import pytest
from sqlalchemy import select, text

from flowyard.credentials import kinds, service
from flowyard.models import AuditEvent, ExecutionStep
from flowyard.net import client as calls
from flowyard.net import guard
from tests._engine import definition, edge, node
from tests._world import API, sign_in
from tests.test_run_to_a_step import run_now, start

MARK = 'Zq7"/+=&%'  # begins every secret here: one that was cut shows it, too


def secret(field: str) -> str:
    return f"{MARK}-{field}-s3cret-0123456789"


# {kind: its values, but for the secrets, which are made up}
PLAIN = {"header": {"name": "X-Api-Key"}, "query": {"name": "api_key"}, "basic": {"user": "robot"},
         "akamai": {"host": "akab-x.luna.akamaiapis.net"}, "jira_cloud": {"site": "https://acme.atlassian.net", "email": "robot@example.com"},
         "telegram": {"token": "123456" + ":Zq7-of-the-bot-s3cret-0123456789"}, "jira_dc": {"address": "https://jira.example.com"}, "ntfy": {"server": "https://ntfy.example.com", "topic": "alarms"},
         "ai_gateway": {"base_url": "https://ai.example.com/v1"}, "discord": {"webhook_url": "https://discord.com/api/" + "webhooks/1/Zq7-hook-s3cret-0123456789"},
         "oauth2": {"grant": "client_credentials", "token_url": "https://idp.example.com/token", "client_id": "flowyard"}}
CALL = {"url": "https://api.example.com/x", "method": "POST", "body": {"a": 1}}
QUERY = {"url": "https://api.example.com/graphql", "query": "{ a }"}
STEPS = [("httpRequest", "auth", kind, CALL) for kind in ("header", "bearer", "basic", "query", "oauth2")] + [
    ("graphql", "auth", kind, QUERY) for kind in ("header", "bearer", "basic", "query", "oauth2")] + [
    ("ai", "ai", kind, {"model": "m", "prompt": "Hi"}) for kind in ("anthropic", "openai", "gemini", "ai_gateway")] + [
    ("notify", kind, kind, {"channels": kind, "text": "Hi", "chat_id": "1", "go_on": True}) for kind in ("telegram", "discord", "ntfy")] + [
    ("telegramSend", "chat", "telegram", {"chat_id": "1", "text": "Hi"}), ("discordSend", "chat", "discord", {"text": "Hi"}),
    ("akamai", "edgegrid", "akamai", {"action": "call", "path": "/papi/v1/x"}),
    ("httpRequest", "secret", "secret", {"url": "https://api.example.com/x?key={{ secret }}", "method": "POST", "body": {"key": "{{ secret }}"},
                                         "headers": [{"name": "X-Key", "value": "{{ secret }}"}]})] + [
    ("jira", "jira", kind, {"what": "issue", "issue_operation": "get", "key": "A-1"}) for kind in ("jira_cloud", "jira_dc")]


def repeated(request: httpx.Request) -> str:
    return f"{request.method} {request.url} {dict(request.headers)} {request.content.decode('utf-8', 'replace')}"


def in_json(said: str) -> bytes:
    """Every word a service has for its failure."""
    return json.dumps({"ok": False, "message": said, "description": said, "detail": said, "title": said, "error_description": said,
                       "errorMessages": [said], "errors": [{"message": said}], "error": {"message": said, "type": said, "code": said}}).encode()


def answered(status: int, body: str | bytes, kind: str = "text/plain", **headers: str) -> httpx.Response:
    return httpx.Response(status, stream=httpx.ByteStream(body.encode() if isinstance(body, str) else body),
                          headers={"content-type": kind, **{name.replace("_", "-"): value for name, value in headers.items()}})


def raised(kind: type[httpx.TransportError], request: httpx.Request) -> httpx.Response:
    raise kind(f"no way to {repeated(request)}", request=request)


ANSWERS = [
    lambda request: answered(400, in_json(repeated(request)), "application/json"),
    lambda request: answered(400, in_json(repeated(request)).replace(b"/", b"\\/"), "text/plain"),  # as PHP writes JSON, unread
    lambda request: answered(401, repeated(request)),
    lambda request: answered(404, f"<h1>No</h1><pre>{html.escape(repeated(request))}</pre>", "text/html"),
    lambda request: answered(429, in_json(repeated(request)), "application/json", retry_after="99999"),
    lambda request: answered(500, in_json("x" * 180 + repeated(request)), "application/json"),  # where it is cut
    lambda request: answered(302, "", location=f"https://elsewhere.example.net/?was={quote(repeated(request))[:1500]}"),
    lambda request: raised(httpx.ConnectError, request),
    lambda request: raised(httpx.RemoteProtocolError, request),
    lambda request: answered(200, "<html>" + repeated(request), "text/html")]


@pytest.mark.parametrize(("type_", "slot", "kind", "params"), STEPS, ids=[f"{one[0]}-{one[2]}" for one in STEPS])
def test_what_a_service_repeats_is_shown_nowhere(world, monkeypatch, caplog, type_, slot, kind, params):
    client, people, ids = world
    database, given = client.app.state.database, dict(PLAIN.get(kind, {}))
    for field in kinds.FIELDS[kind]:
        if field in kinds.SECRET_FIELDS and field not in given:
            given[field] = secret(field)
    hidden = [value for field, value in given.items() if field in kinds.SECRET_FIELDS]
    assert hidden
    with database.session() as db:
        credential = service.create(db, people["mia"], client.app.state.secret_box, project_id=ids["finance"], name="The key", type=kind,
                                    production=given, production_hosts="*.example.com" if kind in (*kinds.HOST_KINDS, "secret") else "", uat_uses_production=True).id
    asked = []

    def answer(request):
        if kind == "oauth2" and type_ == "graphql" and request.url.path == "/token":  # HTTP Request's gets none
            return answered(200, json.dumps({"access_token": secret("of-the-provider").replace(MARK, "Zq7"), "token_type": "bearer", "expires_in": 9999}), "application/json")
        asked.append(request)
        return ANSWERS[(len(asked) - 1) % len(ANSWERS)](request)

    monkeypatch.setattr(calls, "PinnedTransport", lambda *given, **more: httpx.MockTransport(answer))
    monkeypatch.setattr(guard.GuardScope, "pin", lambda self, host, port: ("192.0.2.1",))  # nobody is asked for a name
    steps = [dict(node(f"s{number}", type_, f"Step {number}", params, 200 * number, settings={"on_error": "continue"}), credentials={slot: credential})
             for number in range(1, len(ANSWERS) + 1)]
    flow = definition([node("m", "manualTrigger", "Start"), *steps], [edge("m", one["id"]) for one in steps])
    caplog.set_level(logging.INFO)
    run_id = start(client, people["mia"], ids["Invoices"], flow)
    run_now(client, run_id)
    assert len(asked) >= len(ANSWERS)
    sign_in(client, people["mia"])
    with database.session() as db:
        kept = "\n".join(str(row) for table in ("executions", "execution_steps") for row in db.execute(text(f"SELECT * FROM {table}")))
        audited = "\n".join(str(one.details) for one in db.scalars(select(AuditEvent)))
        failed = [one["message"] for one in db.scalars(select(ExecutionStep.error)) if one]
    # Notify goes on and says it in its data; to a call an answer of 200 is no failure, and is what it gives
    assert len(failed) == len(ANSWERS) - (type_ in ("httpRequest", "akamai") and kind != "oauth2") or type_ == "notify" and kept.count("failed: ") >= len(ANSWERS)
    places = {"what the run keeps": kept, "the audit": audited, "the log": caplog.text,
              "its page": client.get(f"/workflows/{ids['Invoices']}/runs/{run_id}").text,
              "the API": client.get(f"/api/v1/runs/{run_id}", headers=API).text}
    forms = {MARK, json.dumps(MARK)[1:-1], quote(MARK, safe=""), quote_plus(MARK), "Zq7", "s3cret"}
    for value in hidden:
        forms |= {base64.b64encode(f"{user}:{value}".encode()).decode()[:24] for user in (given.get("user"), given.get("email"), given.get("client_id")) if user}
    found = [(place, form, said[max(0, said.index(form) - 150):said.index(form) + 60]) for place, said in places.items() for form in forms if form in said]
    assert found == []
