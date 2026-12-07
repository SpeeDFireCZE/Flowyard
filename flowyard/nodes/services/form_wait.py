# SPDX-License-Identifier: AGPL-3.0-or-later
"""Form (plan 49; spec 2026-12-05 the step Form; the owner, 5. 12.: as Approval, a notification and the flow waits):
one request of the kind form for all the items that reach it, its link sent through Notify's channels, the run
waiting until somebody fills the form (anyone with the link, or the people and groups chosen, signed in). The form is
Form start's: a title, a description, fields with pages and conditions, the label of Send. Filled, every item goes
on with `form` (the values by name) and `filled_by`; expired, the run fails in words."""
from __future__ import annotations

import json
from typing import Any

from ...engine import StepFailed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import approval, notify

NOBODY_FILLED = N_("Nobody filled the form in time.")
BAD_DEBUG_VALUES = N_('Values when debugging are a JSON object, such as {"city": "Brno"}.')
SKIPPED = ("comment", "debug_answer")  # Approval's own


class FormWait(NodeType):
    type = "formWait"
    label = N_("Form")
    description = N_("Sends a link to a form, waits until somebody fills it, and goes on with the answers.")
    group = "logic"
    credential_slots = notify.Notify.credential_slots
    params = [*[param for param in approval.Approval.params if param["name"] not in SKIPPED],
              {"name": "form_title", "label": N_("Title of the form"), "kind": "text", "default": ""},
              {"name": "form_description", "label": N_("Description of the form"), "kind": "text", "default": "",
               "lines": 4},
              {"name": "fields", "label": N_("Fields"), "kind": "form_fields", "default": []},
              {"name": "send_label", "label": N_("Label of Send"), "kind": "text", "default": "",
               "hint": N_("Empty: Send, in the visitor's language.")},
              {"name": "debug_values", "label": N_("Values when debugging"), "kind": "json", "default": "",
               "hint": N_("Only when debugging step by step: nothing is sent, these are the answers.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        params = ctx.node.get("params") or {}
        wake = ctx.wake
        if wake is None and getattr(ctx.run, "debug", False):  # step by step: pretend, send nothing
            return _go_on(ctx, _debug_values(params), "debugging")
        if wake is not None and wake.get("reason") == "answered":
            return _go_on(ctx, wake.get("values") or {}, wake.get("by"))
        if wake is not None and wake.get("reason") == "expired":
            raise StepFailed(NOBODY_FILLED)
        form = {"title": str(params.get("form_title") or ""), "description": str(params.get("form_description") or ""),
                "fields": params.get("fields") or [], "send_label": str(params.get("send_label") or "")}
        return approval.send_and_wait(ctx, params, {"kind": "form", "form": form})


def _debug_values(params: dict[str, Any]) -> dict[str, Any]:
    given = params.get("debug_values")
    if isinstance(given, dict):
        return given
    try:
        found = json.loads(given) if isinstance(given, str) and given.strip() else {}
    except ValueError:
        raise StepFailed(BAD_DEBUG_VALUES) from None
    if not isinstance(found, dict):
        raise StepFailed(BAD_DEBUG_VALUES)
    return found


def _go_on(ctx: StepContext, values: dict[str, Any], by: Any) -> dict[str, list[Any]]:
    """Every item with the values and who filled them; the files sent become the items' files (plan 49)."""
    files = values.get("_files") if isinstance(values.get("_files"), dict) else {}
    answers = {name: value for name, value in values.items() if name != "_files"}
    return {"main": [{**item, "json": {**item.get("json", {}), "form": answers, "filled_by": by},
                      **({"binary": {**(item.get("binary") or {}), **files}} if files else {})} for item in ctx.items]}


STEPS: tuple[type[NodeType], ...] = (FormWait,)
