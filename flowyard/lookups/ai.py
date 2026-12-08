# SPDX-License-Identifier: AGPL-3.0-or-later
"""The models an AI provider offers (plan 67): Anthropic, OpenAI, Gemini (those that write text) or a gateway's."""
from __future__ import annotations

from typing import Any

from ..nodes.services import ai_providers
from . import loader
from .fetch import get_json


def _ask(kind: str, values: Any, allowed: list[str], timeout: float) -> Any:
    base = ai_providers.api_base(kind, str(values.get("base_url") or "")).rstrip("/")
    key = str(values.get("api_key") or "")
    service = ai_providers.SERVICES.get(kind, kind)
    if kind == "anthropic":
        return get_json(f"{base}/v1/models?limit=1000", values, allowed, timeout, service,
                        [("x-api-key", key), ("anthropic-version", ai_providers.ANTHROPIC_VERSION)])
    if kind == "gemini":
        return get_json(f"{base}/v1beta/models?pageSize=1000", values, allowed, timeout, service,
                        [("x-goog-api-key", key)])
    path = "/v1/models" if kind == "openai" else "/models"  # a gateway's address holds its own /v1
    return get_json(f"{base}{path}", values, allowed, timeout, service,
                    [("Authorization", f"Bearer {key}")] if key else [])


@loader("ai", "model")
def models(values: Any, _params: dict[str, Any], allowed: list[str], timeout: float) -> list[dict[str, str]]:
    found = _ask(values.kind, values, allowed, timeout)
    found = found if isinstance(found, dict) else {}
    if values.kind == "gemini":  # those that write text, by their names without "models/"
        writers = [one for one in found.get("models") or [] if isinstance(one, dict)
                   and "generateContent" in (one.get("supportedGenerationMethods") or [])]
        made = [{"value": str(one.get("name", "")).removeprefix("models/"),
                 "label": str(one.get("displayName") or one.get("name", ""))} for one in writers]
    else:
        made = [{"value": str(one.get("id", "")), "label": str(one.get("display_name") or one.get("id", ""))}
                for one in found.get("data") or [] if isinstance(one, dict) and one.get("id")]
    return [one for one in made if one["value"]]
