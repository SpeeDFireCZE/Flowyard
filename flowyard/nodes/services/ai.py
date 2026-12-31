# SPDX-License-Identifier: AGPL-3.0-or-later
"""The step AI (plan 32; spec 2026-12-04 AI and compare, §2; the owner, 4. 12.: Claude, Gemini, OpenAI, and the
gateways LiteLLM and Bifrost; "Vracet i data"): one question to a model for each item, answered as text or as data of
the shape the step defines (its fields: a name, a type, what it means). The answer is checked against that shape; one
of another shape fails the item, so Retry and On error apply. The item goes on with `ai`: {"text"} or {"data"}, the
model and the tokens used."""
from __future__ import annotations

import re
from typing import Any

from ...engine import StepFailed
from ...engine.alike import trimmed
from ...i18n_keys import N_
from ...whole_numbers import is_number
from ..base import CALL_SECONDS, NodeType, StepContext
from ..values import text
from . import ai_providers

KINDS = ("anthropic", "openai", "gemini", "ai_gateway")
FIELD_TYPES = ("text", "number", "yes_no", "list")
JSON_TYPES = {"text": {"type": "string"}, "number": {"type": "number"}, "yes_no": {"type": "boolean"},
              "list": {"type": "array", "items": {"type": "string"}}}
FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
MAX_FIELDS, MAX_DESCRIPTION = 50, 500
MAX_TOKENS = (1, 64_000)
NO_PROMPT = N_("Fill in the prompt.")
NO_MODEL = N_("Fill in the model.")
NO_FIELDS = N_("Add the fields of the data.")
BAD_TEMPERATURE = N_("A temperature from 0 to 2, or empty.")
BAD_CLAUDE_TEMPERATURE = N_("Claude takes a temperature from 0 to 1, or empty.")


def fields_fit(value: Any) -> bool:
    """The fields of the data as the editor writes them (definitions checks them)."""
    if not isinstance(value, list) or len(value) > MAX_FIELDS:
        return False
    if not all(isinstance(field, dict) and set(field) == {"name", "type", "description"}
               and isinstance(field["name"], str) and FIELD_NAME.fullmatch(field["name"]) is not None
               and field["type"] in FIELD_TYPES and isinstance(field["description"], str)
               and len(field["description"]) <= MAX_DESCRIPTION for field in value):
        return False  # each checked before the names are counted: a name that is no text never crashes (review I3)
    return len({field["name"] for field in value}) == len(value)


def schema_of(fields: list[dict[str, str]]) -> dict[str, Any]:
    """The fields as a JSON schema of an object: every field required, nothing else."""
    return {"type": "object", "additionalProperties": False, "required": [field["name"] for field in fields],
            "properties": {field["name"]: {**JSON_TYPES[field["type"]],
                                           **({"description": field["description"]} if field["description"] else {})}
                           for field in fields}}


def _fits_type(kind: str, value: Any) -> bool:
    if kind == "text":
        return isinstance(value, str)
    if kind == "number":
        return is_number(value)
    if kind == "yes_no":
        return isinstance(value, bool)
    return isinstance(value, list) and all(isinstance(one, str) for one in value)


def checked(fields: list[dict[str, str]], data: Any) -> dict[str, Any]:
    """The data of the shape (its fields only), or StepFailed saying what does not fit."""
    if not isinstance(data, dict):
        raise StepFailed(ai_providers.NOT_THE_SHAPE, detail="no object")
    for field in fields:
        name = field["name"]
        if name not in data:
            raise StepFailed(ai_providers.NOT_THE_SHAPE, detail=f"no {name}")
        if not _fits_type(field["type"], data[name]):
            raise StepFailed(ai_providers.NOT_THE_SHAPE, detail=f"{name} is no {field['type']}")
    return {field["name"]: data[field["name"]] for field in fields}


def _temperature(value: Any, kind: str) -> float | None:
    """Empty: the model's own. A decimal comma too (review M7); Claude takes 0 to 1, the others 0 to 2 (review M6)."""
    if value in (None, ""):
        return None
    try:
        found = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError):
        raise StepFailed(BAD_TEMPERATURE) from None
    if kind == "anthropic" and not 0 <= found <= 1:
        raise StepFailed(BAD_CLAUDE_TEMPERATURE)
    if not 0 <= found <= 2:
        raise StepFailed(BAD_TEMPERATURE)
    return found


class Ai(NodeType):
    type = "ai"
    section = "ai"
    label = N_("AI")
    description = N_("Asks a model (Claude, OpenAI, Gemini or an AI gateway) for each item: text, or data of a shape.")
    group = "action"
    credential_slots = [{"name": "ai", "label": N_("Model provider"), "types": list(KINDS)}]
    params = [
        {"name": "model", "load": {}, "label": N_("Model"), "kind": "text", "default": "", "required": True,
         "hint": N_("As the provider names it, such as claude-sonnet-5-5, gpt-5-mini or gemini-2.5-flash.")},
        {"name": "system", "label": N_("Instructions"), "kind": "text", "default": "", "lines": 4,
         "hint": N_("Who the model is and how it answers (optional).")},
        {"name": "prompt", "label": N_("Prompt"), "kind": "text", "default": "", "required": True, "lines": 6,
         "hint": N_("{{ }} takes the item's data.")},
        {"name": "answer", "label": N_("Answer"), "kind": "choice", "choices": ["text", "data"],
         "choice_labels": {"text": N_("Text"), "data": N_("Data of a shape")}, "default": "text"},
        {"name": "fields", "label": N_("Fields of the data"), "kind": "data_fields", "default": [],
         "shown_when": {"answer": ["data"]}},
        {"name": "temperature", "label": N_("Temperature"), "kind": "text", "default": "",
         "hint": N_("0 to 2 (Claude 0 to 1); empty: the model's own, which a reasoning model needs. Lower answers the "
                    "same way more often.")},
        {"name": "max_tokens", "label": N_("Longest answer (tokens)"), "kind": "number", "within": MAX_TOKENS, "whole": True, "default": 4096,
         "hint": N_("A model that reasons counts its reasoning in it too.")},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 120},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("ai")
        kind = values.kind
        prompt, model = text(ctx.param("prompt", index)), ctx.text("model", index)
        if not prompt.strip():
            raise StepFailed(NO_PROMPT)
        if not model:
            raise StepFailed(NO_MODEL)
        fields = ctx.raw("fields") if ctx.param("answer", index) == "data" else None
        if fields is not None and not (fields and fields_fit(fields)):
            raise StepFailed(NO_FIELDS)
        tokens = ctx.param("max_tokens", index)
        tokens = int(tokens) if is_number(tokens) else 4096
        question = ai_providers.Question(model=model[:200], system=text(ctx.param("system", index)),
                                         prompt=prompt, temperature=_temperature(ctx.param("temperature", index), kind),
                                         max_tokens=min(max(tokens, MAX_TOKENS[0]), MAX_TOKENS[1]),
                                         schema=schema_of(fields) if fields else None)
        answer = ai_providers.ask(ctx, values, question, ctx.param("timeout_seconds", index) or 120)
        said: dict[str, Any] = {"data": checked(fields, answer.data)} if fields else {"text": trimmed(answer.text or "")}
        said.update(model=answer.model, tokens={"in": answer.tokens_in, "out": answer.tokens_out})
        return {"main": [{**item, "json": {**item.get("json", {}), "ai": said}}]}


STEPS: tuple[type[NodeType], ...] = (Ai,)
