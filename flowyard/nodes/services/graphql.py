# SPDX-License-Identifier: AGPL-3.0-or-later
"""GraphQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 6): a query and its variables posted to
an endpoint through HTTP Request's client (its guard and limits) and Authentication; the answer's `data` and
`errors`, which fail the step unless told not to."""
from __future__ import annotations

import json
from typing import Any

from ...credentials.runtime import mask
from ...engine import StepFailed
from ...i18n_keys import N_
from ...masking import cut
from ..base import CALL_SECONDS, NodeType, StepContext
from ..steps import authenticate
from ..values import text
from . import MAX_SAID

HAS_ERRORS = N_("The GraphQL answer has errors: {detail}")
NOT_GRAPHQL = N_("The answer is no GraphQL answer (HTTP {status}): {detail}")
NO_QUERY = N_("Fill in the query.")


class Graphql(NodeType):
    type = "graphql"
    label = N_("GraphQL")
    description = N_("Sends a GraphQL query and gives its data.")
    group = "action"
    credential_slots = [{"name": "auth", "label": N_("Authentication"),
                         "types": ["header", "bearer", "basic", "query", "oauth2"], "optional": True}]
    params = [
        {"name": "url", "label": N_("URL"), "kind": "text", "default": "", "required": True, "holds": "address"},
        {"name": "query", "label": N_("Query"), "kind": "text", "default": "", "required": True, "lines": 8, "code": True, "holds": "graphql"},
        {"name": "variables", "label": N_("Variables"), "kind": "json", "default": None},
        {"name": "operation_name", "label": N_("Operation name"), "kind": "text", "default": "",
         "hint": N_("When the query holds several.")},
        {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": CALL_SECONDS, "default": 30},
        {"name": "fail_on_errors", "label": N_("Fail when the answer has errors"), "kind": "switch", "default": True},
    ]

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        query = ctx.text("query", index)
        if not query:
            raise StepFailed(NO_QUERY)
        body: dict[str, Any] = {"query": query}
        variables = ctx.param("variables", index)
        if variables not in (None, "", {}):
            body["variables"] = variables
        if name := ctx.text("operation_name", index):
            body["operationName"] = name
        url = ctx.param("url", index)
        headers: list[tuple[str, str]] = []
        params: list[tuple[str, str]] = []
        secret_headers, keep, hidden = authenticate(ctx, url, headers, params)
        answer = ctx.call("POST", url, seconds=ctx.param("timeout_seconds", index), hidden=hidden, params=params,
                          headers=headers, json_body=body, form="json", secret_headers=secret_headers, keep_secrets=keep)
        found = answer.fields
        if not ("data" in found or "errors" in found):
            raise StepFailed(NOT_GRAPHQL, status=answer.status,
                             detail=cut(" ".join(mask(text(answer.body), hidden).split()), MAX_SAID))
        errors = found.get("errors") or []
        if errors and ctx.param("fail_on_errors", index):
            raise StepFailed(HAS_ERRORS, detail=cut(mask(json.dumps(errors, ensure_ascii=False), hidden), MAX_SAID))
        return {"main": [{**item, "json": {**item.get("json", {}), "graphql": {"data": found.get("data"), "errors": errors}}}]}


STEPS: tuple[type[NodeType], ...] = (Graphql,)
