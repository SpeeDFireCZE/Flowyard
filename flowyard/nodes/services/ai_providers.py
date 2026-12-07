# SPDX-License-Identifier: AGPL-3.0-or-later
"""One question to a model and its answer, by provider (plan 32; spec 2026-12-04 AI and compare, §2): Claude's
Messages API, OpenAI's Chat Completions (also an OpenAI-compatible gateway: LiteLLM, Bifrost, a model of one's own)
and Gemini's generateContent, from their public API references. Data of a shape are asked as each says: Claude a tool
it must call, OpenAI a JSON schema, Gemini a response schema. The key travels in a header, never in the address or the
body; a request goes through the run's guard of hosts, by its clock."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ...credentials.runtime import mask
from ...engine import StepFailed
from ...i18n_keys import N_
from ...net import client as http
from ..steps import REQUEST_MESSAGES

ANTHROPIC_API = "https://api.anthropic.com"  # the tests point these at a provider of their own
OPENAI_API = "https://api.openai.com"
GEMINI_API = "https://generativelanguage.googleapis.com"
ANTHROPIC_VERSION = "2023-06-01"
TOOL = "answer"

REFUSED = N_("{service} refused the question: {detail}")
NO_ANSWER = N_("{service} gave no answer: {detail}")
NOT_THE_SHAPE = N_("The answer is not of the shape the step asks for: {detail}")
CUT = N_("The answer reached the longest answer ({max} tokens) and was cut off; a model that reasons counts its "
         "reasoning in it too: allow a longer answer.")
# Why a provider stopped (review of plan 32, I1): at the length the step allowed, or blocked; an empty or cut text is
# never a success.
CUT_OFF = {"length", "max_tokens", "MAX_TOKENS"}
BLOCKED = {"content_filter", "refusal", "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "OTHER",
           "LANGUAGE", "IMAGE_SAFETY", "MALFORMED_FUNCTION_CALL"}
SERVICES = {"anthropic": "Claude", "openai": "OpenAI", "gemini": "Gemini", "ai_gateway": "The AI gateway"}


@dataclass(frozen=True)
class Question:
    model: str
    system: str
    prompt: str
    temperature: float | None
    max_tokens: int
    schema: dict[str, Any] | None  # a JSON schema of an object: data of that shape; None: text


@dataclass(frozen=True)
class Answer:
    text: str | None
    data: Any
    model: str
    tokens_in: int
    tokens_out: int


def api_base(kind: str, base: str) -> str:
    """Where a kind's questions go: the provider's own API, or a gateway's address."""
    return {"anthropic": ANTHROPIC_API, "openai": OPENAI_API, "gemini": GEMINI_API}.get(kind, base)


def _whole(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _request(kind: str, base: str, key: str, question: Question) -> tuple[str, list[tuple[str, str]], dict[str, Any]]:
    """The address, the headers and the body of the question to a provider."""
    if kind == "anthropic":
        body: dict[str, Any] = {"model": question.model, "max_tokens": question.max_tokens,
                                "messages": [{"role": "user", "content": question.prompt}]}
        if question.system:
            body["system"] = question.system
        if question.temperature is not None:
            body["temperature"] = question.temperature
        if question.schema is not None:
            body["tools"] = [{"name": TOOL, "description": "Give the answer in this shape.",
                              "input_schema": question.schema}]
            body["tool_choice"] = {"type": "tool", "name": TOOL}
        return (f"{ANTHROPIC_API}/v1/messages",
                [("x-api-key", key), ("anthropic-version", ANTHROPIC_VERSION)], body)
    if kind == "gemini":
        config: dict[str, Any] = {"maxOutputTokens": question.max_tokens}
        if question.temperature is not None:
            config["temperature"] = question.temperature
        if question.schema is not None:
            config["responseMimeType"] = "application/json"
            config["responseSchema"] = _gemini_schema(question.schema)
        body = {"contents": [{"role": "user", "parts": [{"text": question.prompt}]}], "generationConfig": config}
        if question.system:
            body["systemInstruction"] = {"parts": [{"text": question.system}]}
        model = question.model.removeprefix("models/")  # as Gemini's list of models names them (review M12)
        return (f"{GEMINI_API}/v1beta/models/{quote(model, safe='')}:generateContent",
                [("x-goog-api-key", key)], body)
    messages = [{"role": "system", "content": question.system}] if question.system else []
    messages.append({"role": "user", "content": question.prompt})
    body = {"model": question.model, "messages": messages}
    # OpenAI's own takes max_completion_tokens (its reasoning models refuse max_tokens); gateways take max_tokens
    body["max_completion_tokens" if kind == "openai" else "max_tokens"] = question.max_tokens
    if question.temperature is not None:
        body["temperature"] = question.temperature
    if question.schema is not None:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": TOOL, "schema": question.schema, "strict": True}}
    url = f"{OPENAI_API}/v1/chat/completions" if kind == "openai" else f"{base.rstrip('/')}/chat/completions"
    headers = [("Authorization", f"Bearer {key}")] if key else []
    return url, headers, body


def _gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A JSON schema in Gemini's words (an OpenAPI subset: no additionalProperties)."""
    found = {key: value for key, value in schema.items() if key != "additionalProperties"}
    if isinstance(found.get("type"), str):  # its enum in capitals: STRING, OBJECT… (review of plan 32, I2)
        found["type"] = found["type"].upper()
    if "properties" in found:
        found["properties"] = {name: _gemini_schema(one) for name, one in found["properties"].items()}
        found["propertyOrdering"] = list(found["properties"])
    if "items" in found:
        found["items"] = _gemini_schema(found["items"])
    return found


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _stopped(kind: str, reason: Any, question: Question) -> None:
    """A cut or blocked answer fails the item (review of plan 32, I1)."""
    if reason in CUT_OFF:
        raise StepFailed(CUT, max=question.max_tokens)
    if reason in BLOCKED:
        raise StepFailed(NO_ANSWER, service=SERVICES[kind], detail=str(reason))


def _parts(kind: str, found: dict[str, Any], question: Question) -> tuple[str, Any, str, tuple[int, int]]:
    """The answer's text (or a tool's data: Claude's), the model and the tokens (in, out); every level checked to be
    of its kind (review M5)."""
    service = SERVICES[kind]
    if kind == "anthropic":
        blocks = [block for block in _list(found.get("content")) if isinstance(block, dict)]
        usage = _dict(found.get("usage"))
        _stopped(kind, found.get("stop_reason"), question)
        called = next((block.get("input") for block in blocks if block.get("type") == "tool_use"
                       and block.get("name") == TOOL), None)
        text = "".join(str(block.get("text", "")) for block in blocks if block.get("type") == "text")
        return (text, called, str(found.get("model") or question.model),
                (_whole(usage.get("input_tokens")), _whole(usage.get("output_tokens"))))
    if kind == "gemini":
        candidates = [one for one in _list(found.get("candidates")) if isinstance(one, dict)]
        if not candidates:
            reason = _dict(found.get("promptFeedback")).get("blockReason") or "no candidate"
            raise StepFailed(NO_ANSWER, service=service, detail=str(reason)[:200])
        _stopped(kind, candidates[0].get("finishReason"), question)
        parts = _list(_dict(candidates[0].get("content")).get("parts"))
        usage = _dict(found.get("usageMetadata"))
        thinking = _whole(usage.get("thoughtsTokenCount"))  # its reasoning, counted apart (review M13)
        return ("".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)), None,
                str(found.get("modelVersion") or question.model),
                (_whole(usage.get("promptTokenCount")), _whole(usage.get("candidatesTokenCount")) + thinking))
    choices = [one for one in _list(found.get("choices")) if isinstance(one, dict)]
    if not choices:
        raise StepFailed(NO_ANSWER, service=service, detail="no choice")
    message = _dict(choices[0].get("message"))
    if message.get("refusal"):
        raise StepFailed(NO_ANSWER, service=service, detail=str(message["refusal"])[:300])
    _stopped(kind, choices[0].get("finish_reason"), question)
    usage = _dict(found.get("usage"))
    return (str(message.get("content") or ""), None, str(found.get("model") or question.model),
            (_whole(usage.get("prompt_tokens")), _whole(usage.get("completion_tokens"))))


def _no_number(text: str) -> Any:
    raise ValueError(text)  # NaN or Infinity is no number of JSON (review M8)


def _answer(kind: str, found: dict[str, Any], question: Question) -> Answer:
    """The provider's answer: its text, or its data (parsed, not yet checked against the shape)."""
    text, called, model, tokens = _parts(kind, found, question)
    if question.schema is None:
        if not text.strip():
            raise StepFailed(NO_ANSWER, service=SERVICES[kind], detail="an empty text")
        return Answer(text, None, model, *tokens)
    if kind == "anthropic":
        if called is None:
            raise StepFailed(NOT_THE_SHAPE, detail="no data")
        return Answer(None, called, model, *tokens)
    try:
        return Answer(None, json.loads(text, parse_constant=_no_number), model, *tokens)
    except ValueError:
        raise StepFailed(NOT_THE_SHAPE, detail="no JSON") from None


def ask(kind: str, values: Any, question: Question, *, timeout: float, allowed: list[str], save_file: Any,
        secrets: list[str]) -> Answer:
    """Ask, and the answer; StepFailed in words (never a secret)."""
    url, headers, body = _request(kind, str(values.get("base_url") or ""), str(values.get("api_key") or ""), question)
    service = SERVICES[kind]
    try:
        answer = http.send("POST", url, params=[], headers=headers, json_body=body, timeout=timeout, allowed=allowed,
                           form="auto", to_file=save_file, fail_status=False,
                           secret_headers=("x-api-key", "x-goog-api-key", "Authorization"))
    except http.RequestFailed as failed:
        raise StepFailed(REQUEST_MESSAGES[failed.kind], **mask(failed.values, secrets)) from None
    found = answer.body if isinstance(answer.body, dict) else {}
    if answer.status >= 400:  # its words, or the status and the start of a page (a proxy's; review M4)
        said = found.get("error")
        detail = (said.get("message") if isinstance(said, dict) else said) or \
            f"HTTP {answer.status}: {str(answer.body or '')[:200]}"
        raise StepFailed(REFUSED, service=service, detail=mask(str(detail), secrets)[:500])
    if not isinstance(answer.body, dict):
        raise StepFailed(NO_ANSWER, service=service, detail=f"HTTP {answer.status}: no JSON")
    return _answer(kind, found, question)
