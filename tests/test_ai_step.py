# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 32, Task 2 (spec 2026-12-04 AI and compare, §2; the owner, 4. 12.: "Vracet i data"): the step AI asks Claude,
OpenAI, Gemini or an OpenAI-compatible gateway one question for each item and answers text, or data of the shape the
step defines (checked: an answer of another shape fails the item). A fake provider answers here; no network."""
from __future__ import annotations

import json

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import ai_providers
from tests._engine import context, definition, edge, node
from tests.fakes.http import Handler, serving

KEY = "sk-" + "test-0123456789abcdefghijklmnop"  # in one piece GitHub's push protection stops it
SEEN: list[dict] = []
REPLY: dict = {}  # what the fake provider answers: {"text": …} or {"data": {…}}, or {"status": 401}


class _Provider(Handler):
    def do_POST(self):  # noqa: N802
        body = json.loads(self.content())
        SEEN.append({"path": self.path, "body": body, "headers": self.lowered()})
        status = REPLY.get("status", 200)
        finish = REPLY.get("finish")
        if "html" in REPLY:  # a proxy's page in front of a gateway
            self.answer(status, REPLY["html"].encode(), "text/html")
            return
        if "raw" in REPLY:
            answer = REPLY["raw"]
        elif status != 200:
            answer = {"error": {"message": f"invalid key {KEY}"}}
        elif self.path.startswith("/v1/messages"):
            content = ([{"type": "tool_use", "name": "answer", "input": REPLY["data"]}] if "data" in REPLY
                       else [{"type": "text", "text": REPLY["text"]}])
            answer = {"model": "claude-test", "content": content, "stop_reason": finish or "end_turn",
                      "usage": {"input_tokens": 10, "output_tokens": 5}}
        elif ":generateContent" in self.path:
            text = json.dumps(REPLY["data"]) if "data" in REPLY else REPLY["text"]
            candidate = {"finishReason": finish or "STOP"}
            if not REPLY.get("no_parts"):
                candidate["content"] = {"parts": [{"text": text}]}
            answer = {"modelVersion": "gemini-test", "candidates": [candidate],
                      "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5,
                                        **({"thoughtsTokenCount": 7} if REPLY.get("thoughts") else {})}}
        else:
            text = json.dumps(REPLY["data"]) if "data" in REPLY else REPLY["text"]
            answer = {"model": "gpt-test", "choices": [{"message": {"role": "assistant", "content": text},
                                                        "finish_reason": finish or "stop"}],
                      "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        self.answer(status, answer)


@pytest.fixture(scope="module")
def server():
    with serving(_Provider) as address:
        yield f"http://{address}"


@pytest.fixture(autouse=True)
def providers(server, monkeypatch):
    for name in ("ANTHROPIC_API", "OPENAI_API", "GEMINI_API"):
        monkeypatch.setattr(ai_providers, name, server)
    SEEN.clear()
    REPLY.clear()


FIELDS = [{"name": "sentiment", "type": "text", "description": "positive or negative"},
          {"name": "score", "type": "number", "description": "0 to 1"},
          {"name": "urgent", "type": "yes_no", "description": ""},
          {"name": "tags", "type": "list", "description": "topics"}]


def run(kind, params, *, values=None, items=({"json": {"name": "Ada"}},)):
    values = values or {"api_key": KEY}
    credential = Values(values, ["127.0.0.1"], kind, "Model", "uat")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("a", "ai", "Ask", {"model": "test-model", "prompt": "Greet {{ json.name }}",
                                                    "system": "Be brief.", **params}, 200), credentials={"ai": 1})],
                      [edge("m", "a")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=list(items),
                       context=context(allowed_hosts=["127.0.0.1"], credential=lambda chosen: credential),
                       on_step=records.append)
    return outcome, records[-1]


GATEWAY = {"base_url": "", "api_key": KEY}


@pytest.mark.parametrize("kind", ["anthropic", "openai", "gemini", "ai_gateway"])
def test_a_text_answer_for_each_item(server, kind):
    REPLY["text"] = "Hello Ada"
    values = {**GATEWAY, "base_url": f"{server}/v1"} if kind == "ai_gateway" else None
    outcome, record = run(kind, {"answer": "text"}, values=values)
    assert outcome.status == "success", record.error
    answer = record.outputs["main"][0]["json"]["ai"]
    assert answer["text"] == "Hello Ada" and answer["tokens"] == {"in": 10, "out": 5} and answer["model"]
    sent = json.dumps(SEEN[0]["body"])
    assert "Greet Ada" in sent and "Be brief." in sent and KEY not in sent  # the key in a header only
    headers = SEEN[0]["headers"]
    assert {"anthropic": headers.get("x-api-key"), "openai": headers.get("authorization"),
            "gemini": headers.get("x-goog-api-key"), "ai_gateway": headers.get("authorization")}[kind] in (
        KEY, f"Bearer {KEY}")


def test_an_answer_is_its_words_alone(server):
    REPLY["text"] = " yes\n"
    assert run("anthropic", {"answer": "text"})[1].outputs["main"][0]["json"]["ai"]["text"] == "yes"


@pytest.mark.parametrize("kind", ["anthropic", "openai", "gemini", "ai_gateway"])
def test_a_data_answer_of_the_step_s_shape(server, kind):
    REPLY["data"] = {"sentiment": "positive", "score": 0.9, "urgent": False, "tags": ["billing"]}
    values = {**GATEWAY, "base_url": f"{server}/v1"} if kind == "ai_gateway" else None
    outcome, record = run(kind, {"answer": "data", "fields": FIELDS}, values=values)
    assert outcome.status == "success", record.error
    assert record.outputs["main"][0]["json"]["ai"]["data"] == REPLY["data"]
    sent = json.dumps(SEEN[0]["body"])
    assert "sentiment" in sent and "positive or negative" in sent  # the shape went with the question


@pytest.mark.parametrize("data", [{"sentiment": "x"}, {"sentiment": 1, "score": 1, "urgent": True, "tags": []},
                                  {"sentiment": "x", "score": "high", "urgent": True, "tags": []},
                                  {"sentiment": "x", "score": 1, "urgent": True, "tags": [1]}])
def test_an_answer_of_another_shape_fails_the_item(data):
    REPLY["data"] = data
    outcome, record = run("anthropic", {"answer": "data", "fields": FIELDS})
    assert outcome.status == "error" and "shape" in json.dumps(record.error)


def test_an_answer_that_is_no_json_fails_the_item():
    REPLY["text"] = "Sure! Here it is: {"
    outcome, record = run("openai", {"answer": "data", "fields": FIELDS})
    assert outcome.status == "error" and "shape" in json.dumps(record.error)


def test_a_refusal_of_the_provider_is_said_without_the_key():
    REPLY["status"] = 401
    outcome, record = run("openai", {"answer": "text"})
    said = json.dumps(record.error)
    assert outcome.status == "error" and "invalid key" in said and KEY not in said


def test_a_gateway_without_a_key_sends_none(server):
    REPLY["text"] = "x"
    outcome, _record = run("ai_gateway", {"answer": "text"}, values={"base_url": f"{server}/v1", "api_key": ""})
    assert outcome.status == "success" and "authorization" not in SEEN[0]["headers"]
    assert SEEN[0]["path"] == "/v1/chat/completions"


def test_the_fields_of_the_data_are_checked_in_the_definition():
    from flowyard import definitions

    def problems(fields):
        flow = definition([node("m", "manualTrigger", "Start"),
                           node("a", "ai", "Ask", {"model": "m", "prompt": "p", "answer": "data", "fields": fields})],
                          [edge("m", "a")])
        return [problem.field for problem in definitions.check(flow, full=False)[0]]

    assert problems(FIELDS) == []
    assert "fields" in problems([{"name": "1bad", "type": "text", "description": ""}])
    assert "fields" in problems([{"name": "a", "type": "date", "description": ""}])
    assert "fields" in problems([{"name": "a", "type": "text", "description": ""}] * 2)  # one name twice
    assert "fields" in problems([{"name": ["a"], "type": "text", "description": ""}])  # review I3: no crash



# The review of plan 32.

@pytest.mark.parametrize(("kind", "finish", "extra", "said"), [
    ("openai", "length", {"text": ""}, "longest answer"),
    ("anthropic", "max_tokens", {"text": "cut"}, "longest answer"),
    ("gemini", "MAX_TOKENS", {"text": "", "no_parts": True}, "longest answer"),
    ("gemini", "SAFETY", {"text": "", "no_parts": True}, "gave no answer"),
    ("anthropic", "refusal", {"text": ""}, "gave no answer"),
    ("openai", "content_filter", {"text": ""}, "gave no answer"),
])
def test_a_cut_or_blocked_answer_fails_the_item(kind, finish, extra, said):
    """I1: never an empty text as a success."""
    REPLY.update(finish=finish, **extra)
    outcome, record = run(kind, {"answer": "text"})
    assert outcome.status == "error" and said in json.dumps(record.error)


def test_gemini_gets_its_schema_s_types_in_capitals():
    """I2."""
    REPLY["data"] = {"sentiment": "positive", "score": 0.9, "urgent": False, "tags": []}
    run("gemini", {"answer": "data", "fields": FIELDS})
    schema = SEEN[0]["body"]["generationConfig"]["responseSchema"]
    assert schema["type"] == "OBJECT" and schema["properties"]["tags"] == {"type": "ARRAY", "items": {"type": "STRING"},
                                                                          "description": "topics"}


def test_a_number_that_is_no_number_fails_the_item():
    """M8."""
    REPLY["text"] = '{"sentiment": "x", "score": NaN, "urgent": true, "tags": []}'
    outcome, record = run("openai", {"answer": "data", "fields": FIELDS})
    assert outcome.status == "error" and "shape" in json.dumps(record.error)


def test_a_gateway_s_error_page_says_its_status(server):
    """M4."""
    REPLY.update(status=502, html="<html>Bad gateway</html>")
    outcome, record = run("ai_gateway", {"answer": "text"}, values={"base_url": f"{server}/v1", "api_key": KEY})
    assert outcome.status == "error" and "502" in json.dumps(record.error)


def test_an_answer_of_a_strange_shape_says_so():
    """M5."""
    REPLY["raw"] = {"choices": ["not an object"]}
    outcome, record = run("openai", {"answer": "text"})
    assert outcome.status == "error" and "gave no answer" in json.dumps(record.error)


def test_a_temperature_in_czech_and_claude_s_range():
    """M6, M7."""
    REPLY["text"] = "x"
    outcome, _record = run("openai", {"answer": "text", "temperature": "0,5"})
    assert outcome.status == "success" and SEEN[-1]["body"]["temperature"] == 0.5
    outcome, record = run("anthropic", {"answer": "text", "temperature": "1.5"})
    assert outcome.status == "error" and "0 to 1" in json.dumps(record.error)


def test_gemini_takes_a_model_as_its_list_names_it_and_counts_its_thoughts():
    """M12, M13."""
    REPLY.update(text="x", thoughts=True)
    outcome, record = run("gemini", {"answer": "text", "model": "models/gemini-test"})
    assert outcome.status == "success" and SEEN[-1]["path"].startswith("/v1beta/models/gemini-test:")
    assert record.outputs["main"][0]["json"]["ai"]["tokens"] == {"in": 10, "out": 12}


def test_a_key_never_goes_over_plain_http_to_a_public_gateway():
    """M9: an http:// gateway is an internal one."""
    REPLY["text"] = "x"
    credential = {"base_url": "http://93.184.216.34/v1", "api_key": KEY}
    values = Values(credential, ["93.184.216.34"], "ai_gateway", "Model", "uat")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("a", "ai", "Ask", {"model": "m", "prompt": "p", "answer": "text"}, 200),
                            credentials={"ai": 1})], [edge("m", "a")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}],
                       context=context(allowed_hosts=["93.184.216.34"], credential=lambda chosen: values),
                       on_step=records.append)
    assert outcome.status == "error" and "https" in json.dumps(records[-1].error) and SEEN == []


# --- audit of 24. 12. 2026 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "reason", "said"), [
    ("anthropic", "model_context_window_exceeded", ai_providers.TOO_MUCH), ("anthropic", "pause_turn", ai_providers.NO_ANSWER),
    ("anthropic", "max_tokens", ai_providers.CUT), ("gemini", "MAX_TOKENS", ai_providers.CUT),
    ("gemini", "UNEXPECTED_TOOL_CALL", ai_providers.NO_ANSWER), ("gemini", "ONE_OF_TOMORROW", ai_providers.NO_ANSWER),
    ("openai", "error", ai_providers.NO_ANSWER), ("openai", "content_filter", ai_providers.NO_ANSWER)])
def test_only_an_answer_that_came_to_its_end_is_one(kind, reason, said):
    """The reasons nobody had listed were taken for an end: half of an answer went on as a whole one."""
    REPLY.update(text="The first half of the", finish=reason)
    outcome, record = run(kind, {"answer": "text"})
    assert outcome.status == "error" and record.error["message"] == said, record.error


@pytest.mark.parametrize("reason", ["stop", "STOP", "tool_calls", "eos", None])
def test_a_gateway_s_ways_to_say_the_end(server, reason):
    REPLY["raw"] = {"choices": [{"message": {"content": [{"type": "text", "text": "Hel"}, {"type": "text", "text": "lo"}]},
                                 "finish_reason": reason}]}
    outcome, record = run("ai_gateway", {"answer": "text"}, values={**GATEWAY, "base_url": f"{server}/v1/"})
    assert outcome.status == "success" and record.outputs["main"][0]["json"]["ai"]["text"] == "Hello"
    assert SEEN[-1]["path"] == "/v1/chat/completions"


def test_an_error_a_gateway_says_with_a_200(server):
    REPLY["raw"] = {"error": {"message": f"Rate limit exceeded for {KEY}", "code": 429}}
    outcome, record = run("ai_gateway", {"answer": "text"}, values={**GATEWAY, "base_url": f"{server}/v1"})
    assert outcome.status == "error" and record.error["message"] == ai_providers.REFUSED
    assert record.error["values"]["detail"] == "Rate limit exceeded for ••••"


def test_a_key_is_hidden_before_the_answer_is_cut(server):
    """Cut first, a part of a key at the end was no longer the key anybody looks for."""
    from flowyard.nodes.services import MAX_SAID

    REPLY.update(status=400, raw={"error": {"message": "x" * (MAX_SAID - 10) + KEY}})
    _outcome, record = run("openai", {"answer": "text"})
    assert "sk-" not in json.dumps(record.error) and record.error["values"]["detail"].endswith("x••••")


def test_a_key_goes_in_clear_to_no_public_address_not_even_for_the_list_of_models(monkeypatch):
    from flowyard.lookups import ai as models

    monkeypatch.setattr(ai_providers, "system_resolver", lambda _host, _port: ["93.184.216.34"])
    credential = Values({"base_url": "http://gateway.example.com/v1", "api_key": KEY}, ["gateway.example.com"], "ai_gateway", "G")
    with pytest.raises(walk.StepFailed) as refused:
        models.models(credential, {}, [], 5)
    assert refused.value.message == ai_providers.PUBLIC_OVER_HTTP and SEEN == []
