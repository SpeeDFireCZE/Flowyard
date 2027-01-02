# SPDX-License-Identifier: AGPL-3.0-or-later
"""Form (plan 49; spec 2026-12-05 the step Form; the owner, 5. 12.: as Approval, a notification and the flow waits):
one request of the kind form for all the items that reach it, its link sent through Notify's channels, the run
waiting until somebody fills the form (anyone with the link, or the people and groups chosen, signed in). The form is
Form start's: a title, a description, fields with pages and conditions, the label of Send. Filled, every item goes
on with `form` (the values by name) and `filled_by`; expired, the run fails in words."""
from __future__ import annotations

from typing import Any

from ... import strict_json
from ...engine import StepFailed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from ..values import as_dict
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
               "hint": N_("Only when you run to a step or with pinned data in the editor: nothing is sent, these are the answers. A test call of the whole workflow asks for real.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        params = ctx.node.get("params") or {}
        if ctx.wake is None and ctx.run.debug:  # step by step: pretend, send nothing
            return _go_on(ctx, _debug_values(params), "debugging")
        ended = approval.how_it_ended(ctx)
        if ended and ended["reason"] == "expired":
            raise StepFailed(NOBODY_FILLED)
        if ended:
            return _go_on(ctx, ended.get("values") or {}, ended.get("by"))
        form = {"title": str(params.get("form_title") or ""), "description": str(params.get("form_description") or ""),
                "fields": params.get("fields") or [], "send_label": str(params.get("send_label") or "")}
        return approval.send_and_wait(ctx, params, {"kind": "form", "form": form})


def _debug_values(params: dict[str, Any]) -> dict[str, Any]:
    given = params.get("debug_values")
    if isinstance(given, dict):
        return given
    try:
        found = strict_json.loads(given) if isinstance(given, str) and given.strip() else {}
    except ValueError:
        raise StepFailed(BAD_DEBUG_VALUES) from None
    if not isinstance(found, dict):
        raise StepFailed(BAD_DEBUG_VALUES)
    return found


def _go_on(ctx: StepContext, values: dict[str, Any], by: Any) -> dict[str, list[Any]]:
    """Every item with the values and who filled them; the files sent become the items' files (plan 49)."""
    files = as_dict(values.get("_files"))
    answers = {name: value for name, value in values.items() if name != "_files"}
    return {"main": [{**item, "json": {**item.get("json", {}), "form": answers, "filled_by": by},
                      **({"binary": {**(item.get("binary") or {}), **files}} if files else {})} for item in ctx.items]}


STEPS: tuple[type[NodeType], ...] = (FormWait,)
