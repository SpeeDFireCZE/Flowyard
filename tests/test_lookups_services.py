# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 67: the lists loaded from the services — an AI provider's models, Akamai's contracts, groups and properties,
the Discord bot's text channels, Jira's projects, issue types, priorities and statuses — each through its loader,
with the credential's values, the guard and the service's own words on a refusal (never the key)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard.credentials import runtime
from flowyard.credentials.runtime import Values
from flowyard.engine import StepFailed
from flowyard.lookups import LOADERS, choices  # noqa: F401 - the registry, filled on the first choices()

ROUTES: dict[str, tuple[int, object]] = {}
SEEN: list[tuple[str, dict[str, str]]] = []


class _Service(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        SEEN.append((self.path, {key.lower(): value for key, value in self.headers.items()}))
        status, body = ROUTES.get(self.path.split("?")[0], (404, {"error": "no such path"}))
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        return


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture(autouse=True)
def fresh(monkeypatch, server):
    from flowyard.nodes.services import ai_providers, akamai
    from flowyard.runs import chats

    ROUTES.clear()
    SEEN.clear()
    for name in ("ANTHROPIC_API", "OPENAI_API", "GEMINI_API"):
        monkeypatch.setattr(ai_providers, name, f"http://{server}")
    monkeypatch.setattr(chats, "DISCORD_API", f"http://{server}")
    monkeypatch.setattr(akamai, "SCHEME", "http")
    choices  # the loaders register on import of their modules
    from flowyard.lookups import ai, akamai as akamai_lookups, discord, jira, mail  # noqa: F401


def load(step, param, values, params=None):
    return LOADERS[(step, param)](values, params or {}, ["127.0.0.1"], 5)


def ai_values(kind, **more):
    return Values({"api_key": "key-of-the-lookups-test", **more}, ["127.0.0.1"], kind, "AI")


def test_anthropic_s_models_by_their_names():
    ROUTES["/v1/models"] = (200, {"data": [{"id": "claude-opus-5-5", "display_name": "Claude Opus 5.5"}]})
    assert load("ai", "model", ai_values("anthropic")) == [{"value": "claude-opus-5-5", "label": "Claude Opus 5.5"}]
    assert SEEN[-1][1]["x-api-key"] == "key-of-the-lookups-test" and "anthropic-version" in SEEN[-1][1]


def test_openai_s_and_a_gateway_s_models(server):
    ROUTES["/v1/models"] = (200, {"data": [{"id": "gpt-5"}, {"id": "gpt-5-mini"}]})
    assert [one["value"] for one in load("ai", "model", ai_values("openai"))] == ["gpt-5", "gpt-5-mini"]
    ROUTES["/gateway/models"] = (200, {"data": [{"id": "local-llama"}]})
    gateway = ai_values("ai_gateway", base_url=f"http://{server}/gateway")
    assert [one["value"] for one in load("ai", "model", gateway)] == ["local-llama"]
    assert SEEN[-1][1]["authorization"] == "Bearer key-of-the-lookups-test"


def test_gemini_s_models_that_write_text():
    ROUTES["/v1beta/models"] = (200, {"models": [
        {"name": "models/gemini-3-pro", "displayName": "Gemini 3 Pro", "supportedGenerationMethods": ["generateContent"]},
        {"name": "models/text-embedding", "displayName": "Embedding", "supportedGenerationMethods": ["embedContent"]}]})
    assert load("ai", "model", ai_values("gemini")) == [{"value": "gemini-3-pro", "label": "Gemini 3 Pro"}]


def test_a_refusal_is_said_in_the_service_s_words_never_the_key():  # Review Focus 4
    ROUTES["/v1/models"] = (401, {"error": {"message": "invalid x-api-key key-of-the-lookups-test"}})
    with pytest.raises(StepFailed) as refused:
        load("ai", "model", ai_values("anthropic"))
    said = json.dumps(refused.value.values)
    assert "invalid x-api-key" in said and "key-of-the-lookups-test" not in said


def akamai_values(server):
    return Values({"host": server, "client_token": "akab-ct", "client_secret": "c2VjcmV0", "access_token": "akab-at"},
                  ["127.0.0.1"], "akamai", "Akamai")


def test_akamai_s_contracts_a_contract_s_groups_and_their_properties(server):  # Review Focus 3
    ROUTES["/papi/v1/contracts"] = (200, {"contracts": {"items": [{"contractId": "ctr_1", "contractTypeName": "Direct"}]}})
    ROUTES["/papi/v1/groups"] = (200, {"groups": {"items": [
        {"groupId": "grp_1", "groupName": "Web", "contractIds": ["ctr_1"]},
        {"groupId": "grp_2", "groupName": "Other", "contractIds": ["ctr_9"]}]}})
    ROUTES["/papi/v1/properties"] = (200, {"properties": {"items": [{"propertyId": "prp_7", "propertyName": "www"}]}})
    values = akamai_values(server)
    assert load("akamai", "contract_id", values) == [{"value": "ctr_1", "label": "ctr_1 (Direct)"}]
    assert load("akamai", "group_id", values, {"contract_id": "ctr_1"}) == [{"value": "grp_1", "label": "Web (grp_1)"}]
    assert load("akamai", "property_id", values, {"contract_id": "ctr_1", "group_id": "grp_1"}) == [
        {"value": "prp_7", "label": "www (prp_7)"}]
    path, headers = SEEN[-1]
    assert path == "/papi/v1/properties?contractId=ctr_1&groupId=grp_1" and headers["authorization"].startswith(
        "EG1-HMAC-SHA256") and headers["papi-use-prefixes"] == "true"


def test_the_discord_bot_s_text_channels_by_server():
    ROUTES["/api/v10/users/@me/guilds"] = (200, [{"id": "10", "name": "Team"}])
    ROUTES["/api/v10/guilds/10/channels"] = (200, [{"id": "21", "name": "general", "type": 0},
                                                   {"id": "22", "name": "Voice", "type": 2},
                                                   {"id": "23", "name": "news", "type": 5}])
    values = Values({"token": "bot-token-of-the-test"}, ["127.0.0.1"], "discord_bot", "Bot")
    assert load("discordTrigger", "channel", values) == [{"value": "21", "label": "Team / #general"},
                                                         {"value": "23", "label": "Team / #news"}]
    assert SEEN[-1][1]["authorization"] == "Bot bot-token-of-the-test"


@pytest.mark.parametrize("kind", ["jira_cloud", "jira_dc"])
def test_jira_s_projects_issue_types_priorities_and_statuses(monkeypatch, kind):
    from tests.fake_jira import KINDS, installed

    installed(monkeypatch, kind)
    values_of, host = KINDS[kind]
    values = Values(dict(values_of), [host], kind, "Jira")
    allowed: list[str] = []
    projects = LOADERS[("jira", "project")](values, {}, allowed, 5)
    assert {"value": "ACME", "label": "Acme (ACME)"} in projects
    assert "Task" in [one["value"] for one in LOADERS[("jira", "issue_type")](values, {}, allowed, 5)]
    assert "High" in [one["value"] for one in LOADERS[("jira", "priority")](values, {}, allowed, 5)]
    assert "Done" in [one["value"] for one in LOADERS[("jira", "status")](values, {}, allowed, 5)]


def test_every_field_that_loads_has_its_loader():
    from flowyard import lookups, nodes

    lookups.choices  # noqa: B018
    from flowyard.lookups import ai, akamai, discord, jira, mail  # noqa: F401

    loading = {(step.type, param["name"]) for step in nodes.REGISTRY.values() for param in step.params
               if "load" in param}
    assert loading == set(LOADERS) and len(loading) >= 11
    assert runtime  # the module's values are what a run reads


def test_a_file_instead_of_a_list_is_said_with_the_service_s_name(monkeypatch):  # the code-simplifier's note
    from flowyard.lookups import fetch

    def answering_a_file(*_args, to_file, **_kwargs):
        to_file(None, "list.bin", "application/octet-stream")

    monkeypatch.setattr(fetch.http, "send", answering_a_file)
    with pytest.raises(StepFailed) as refused:
        fetch.get_json("http://127.0.0.1/list", ai_values("openai"), [], 5, "OpenAI", [])
    assert refused.value.values.get("service") == "OpenAI"


def test_folder_names_odd_or_sent_as_literals_never_break_the_list():  # review of plans 64-67, minor 6
    from flowyard.lookups import mail

    lines = [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren) "/" "&Jjo!-"',
             (b'(\\HasNoChildren) "/" {7}', b"Archive"), b'(\\Noselect) "/" "Root"', b")"]
    assert mail._names(lines) == ["&Jjo!-", "Archive", "INBOX"]


def test_discord_lists_within_its_time_and_skips_a_server_it_may_not_read(monkeypatch):  # minor 7
    from flowyard.lookups import discord

    ROUTES["/api/v10/users/@me/guilds"] = (200, [{"id": "10", "name": "Team"}, {"id": "11", "name": "Busy"},
                                                 {"id": "12", "name": "Late"}])
    ROUTES["/api/v10/guilds/10/channels"] = (200, [{"id": "21", "name": "general", "type": 0}])
    ROUTES["/api/v10/guilds/11/channels"] = (429, {"message": "You are being rate limited."})
    ROUTES["/api/v10/guilds/12/channels"] = (200, [{"id": "31", "name": "late", "type": 0}])
    clock = iter([0.0, 0.0, 1.0, 99.0])  # the start, Team, Busy (refused: skipped), Late: past the time
    monkeypatch.setattr(discord, "_now", lambda: next(clock))
    values = Values({"token": "bot-token-of-the-test"}, ["127.0.0.1"], "discord_bot", "Bot")
    assert load("discordTrigger", "channel", values) == [{"value": "21", "label": "Team / #general"}]
