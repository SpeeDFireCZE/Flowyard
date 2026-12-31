# SPDX-License-Identifier: AGPL-3.0-or-later
"""One question to a model and its answer, by provider (plan 32; spec 2026-12-04 AI and compare, §2): Claude's
Messages API, OpenAI's Chat Completions (also an OpenAI-compatible gateway: LiteLLM, Bifrost, a model of one's own)
and Gemini's generateContent, from their public API references. Data of a shape are asked as each says: Claude a tool
it must call, OpenAI a JSON schema, Gemini a response schema. The key travels in a header, never in the address or the
body; a request goes through the run's guard of hosts, by its clock."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from ... import strict_json
from ...credentials.runtime import secrets_of
from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ...net.guard import _ip_or_none, blocked_reason, system_resolver
from ..values import as_dict, as_list
from . import refusal, words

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
TOO_MUCH = N_("The question and its answer are longer together than the model takes, and the answer was cut off: shorten the "
              "question.")
PUBLIC_OVER_HTTP = N_("A gateway at a public address takes https://: over http:// its key would travel in the clear.")
# Why a provider stopped, in small letters: at its end, at the length the step allowed, or at the model's own. Any other
# reason (blocked, broken off, one that is new) is no answer: an empty or cut text is never a success (review of plan 32,
# I1; audit of 24. 12. 2026: what nobody had listed was one).
FINISHED = {"end_turn", "stop_sequence", "tool_use", "stop", "tool_calls", "function_call", "eos", "eos_token", "complete",
            "finish_reason_unspecified"}
CUT_OFF = {"length", "max_tokens"}
MODEL_FULL = {"model_context_window_exceeded", "model_length"}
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


def _public_over_http(base: str) -> bool:
    """A gateway at http:// whose host is a public address: its key would go in the clear (review of plan 32, M9)."""
    parts = urlsplit(base)
    if parts.scheme != "http" or not parts.hostname:
        return False
    literal = _ip_or_none(parts.hostname)
    try:
        found = [literal] if literal else [_ip_or_none(one) for one in system_resolver(parts.hostname, parts.port or 80)]
    except OSError:
        return False  # not found: the request says so
    return any(address is not None and blocked_reason(address) is None for address in found)


def api_base(values: Any) -> str:
    """Where a credential's questions go: the provider's own API, or a gateway's address (PUBLIC_OVER_HTTP for one its key
    would be read on the way to)."""
    base = {"anthropic": ANTHROPIC_API, "openai": OPENAI_API, "gemini": GEMINI_API}.get(values.kind)
    if base is None:
        base = str(values.get("base_url") or "")
        if _public_over_http(base):
            raise StepFailed(PUBLIC_OVER_HTTP)
    return base.rstrip("/")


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
        return (f"{base}/v1/messages",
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
        return (f"{base}/v1beta/models/{quote(model, safe='')}:generateContent",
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
    url = f"{base}/v1/chat/completions" if kind == "openai" else f"{base}/chat/completions"  # a gateway's holds its /v1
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


def _stopped(kind: str, reason: Any, question: Question) -> None:
    """An answer that did not come to its end fails the item (review of plan 32, I1); no reason given is an end."""
    said = str(reason or "stop").lower()
    if said in CUT_OFF:
        raise StepFailed(CUT, max=question.max_tokens)
    if said in MODEL_FULL:
        raise StepFailed(TOO_MUCH)
    if said not in FINISHED:
        raise StepFailed(NO_ANSWER, service=SERVICES[kind], detail=cut(str(reason), 200))


def _parts(kind: str, found: dict[str, Any], question: Question) -> tuple[str, Any, str, tuple[int, int]]:
    """The answer's text (or a tool's data: Claude's), the model and the tokens (in, out); every level checked to be
    of its kind (review M5)."""
    service = SERVICES[kind]
    if kind == "anthropic":
        blocks = [block for block in as_list(found.get("content")) if isinstance(block, dict)]
        usage = as_dict(found.get("usage"))
        _stopped(kind, found.get("stop_reason"), question)
        called = next((block.get("input") for block in blocks if block.get("type") == "tool_use"
                       and block.get("name") == TOOL), None)
        text = "".join(str(block.get("text", "")) for block in blocks if block.get("type") == "text")
        return (text, called, str(found.get("model") or question.model),
                (_whole(usage.get("input_tokens")), _whole(usage.get("output_tokens"))))
    if kind == "gemini":
        candidates = [one for one in as_list(found.get("candidates")) if isinstance(one, dict)]
        if not candidates:
            reason = as_dict(found.get("promptFeedback")).get("blockReason") or "no candidate"
            raise StepFailed(NO_ANSWER, service=service, detail=cut(str(reason), 200))
        _stopped(kind, candidates[0].get("finishReason"), question)
        parts = as_list(as_dict(candidates[0].get("content")).get("parts"))
        usage = as_dict(found.get("usageMetadata"))
        thinking = _whole(usage.get("thoughtsTokenCount"))  # its reasoning, counted apart (review M13)
        return ("".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)), None,
                str(found.get("modelVersion") or question.model),
                (_whole(usage.get("promptTokenCount")), _whole(usage.get("candidatesTokenCount")) + thinking))
    choices = [one for one in as_list(found.get("choices")) if isinstance(one, dict)]
    if not choices:
        raise StepFailed(NO_ANSWER, service=service, detail="no choice")
    message = as_dict(choices[0].get("message"))
    if message.get("refusal"):
        raise StepFailed(NO_ANSWER, service=service, detail=cut(str(message["refusal"]), 300))
    _stopped(kind, choices[0].get("finish_reason"), question)
    usage = as_dict(found.get("usage"))
    content = message.get("content")
    if isinstance(content, list):  # in parts, as some gateways give it
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return (str(content or ""), None, str(found.get("model") or question.model),
            (_whole(usage.get("prompt_tokens")), _whole(usage.get("completion_tokens"))))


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
        return Answer(None, strict_json.loads(text), model, *tokens)
    except ValueError:
        raise StepFailed(NOT_THE_SHAPE, detail="no JSON") from None


def ask(ctx: Any, values: Any, question: Question, seconds: Any) -> Answer:
    """Ask, and the answer; StepFailed in words (never a secret)."""
    url, headers, body = _request(values.kind, api_base(values), str(values.get("api_key") or ""), question)
    service = SERVICES[values.kind]
    answer = ctx.call("POST", url, seconds=seconds, hidden=secrets_of(values), headers=headers, json_body=body, to_file=None,
                      secret_headers=("x-api-key", "x-goog-api-key", "Authorization"))
    if answer.status >= 400 or answer.fields.get("error"):  # some say it with a 200
        raise StepFailed(REFUSED, service=service, detail=refusal(answer, values, "error"))
    if not isinstance(answer.body, dict):
        raise StepFailed(NO_ANSWER, service=service, detail=f"HTTP {answer.status}: no JSON")
    try:
        return _answer(values.kind, answer.body, question)
    except StepFailed as failed:  # what the provider said in it may repeat the question's key
        raise StepFailed(failed.message, **{name: words(one, values) if isinstance(one, str) else one
                                            for name, one in failed.values.items()}) from None
