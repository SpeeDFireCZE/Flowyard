# SPDX-License-Identifier: AGPL-3.0-or-later
"""Approval (plan 35; spec 2026-12-04-flowyard-approval-design.md, 1; the owner, 4. 12.): one request for all the
items that reach it, through Notify's channels, with the link to the answer page after the text; the run waits
(engine.WaitForAnswer) until somebody answers, the request expires or it is time to remind. Anyone with the link
answers, or only the people and groups chosen (signed in). The items go on through Approved, Rejected or Expired,
each with `approval`: the answer, who, when and the comment."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from ...engine import StepFailed, WaitForAnswer
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import notify

WHO = {"link": N_("Anyone with the link"), "signed_in": N_("Signed-in people I choose")}
UNITS = {"hours": N_("Hours"), "days": N_("Days")}
ANSWERS = {"approved": N_("Approved"), "rejected": N_("Rejected"), "expired": N_("Expired")}
LONGEST = timedelta(days=30)
CALLED_WAITING = N_("A workflow called with Wait for it cannot wait for an approval.")
BAD_VALIDITY = N_("Valid for 1 hour to 30 days.")
BAD_REMINDER = N_("Remind after 1 hour or more, and before the request expires.")
NO_APPROVERS = N_("Choose the people or groups who may answer.")
REMINDER = "Reminder: "  # before the title of the reminder (in the message, as the author wrote the rest)


def _period(params: dict[str, Any], number: str, unit: str) -> timedelta | None:
    """A number of hours or days of the step's params; None when it is no whole number."""
    value = params.get(number)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        amount = int(str(value).strip())
    except ValueError:
        return None
    return timedelta(days=amount) if params.get(unit) == "days" else timedelta(hours=amount)


def _on(params: dict[str, Any], name: str) -> bool:
    """Whether the switch `name` of the step's params is on."""
    return params.get(name) in (True, "true")


def _approvers(params: dict[str, Any]) -> list[str]:
    return [one for one in params.get("approvers") or [] if isinstance(one, str)]


def problems(params: dict[str, Any]) -> list[tuple[str, str]]:
    """(param, sentence) for each setting out of its range (flowyard.definitions and the step itself)."""
    found: list[tuple[str, str]] = []
    valid = _period(params, "valid_for", "valid_unit") if _on(params, "validity") else None
    if _on(params, "validity") and (valid is None or not timedelta(hours=1) <= valid <= LONGEST):
        found.append(("valid_for", BAD_VALIDITY))
    if _on(params, "reminder"):
        remind = _period(params, "remind_after", "remind_unit")
        if remind is None or remind < timedelta(hours=1) or remind > LONGEST or (valid is not None and remind >= valid):
            found.append(("remind_after", BAD_REMINDER))
    if params.get("who") == "signed_in" and not _approvers(params):
        found.append(("approvers", NO_APPROVERS))
    return found


class Approval(NodeType):
    type = "approval"
    label = N_("Approval")
    description = N_("Asks a person to approve, waits for the answer, and goes on by it.")
    group = "logic"
    outputs = ("approved", "rejected", "expired")
    output_labels = ANSWERS
    credential_slots = notify.Notify.credential_slots
    params = [*[param for param in notify.Notify.params if param["name"] != "go_on"],
              {"name": "who", "label": N_("Who may answer"), "kind": "choice", "choices": list(WHO),
               "choice_labels": WHO, "default": "link",
               "hint": N_("With the link, anyone who gets the message answers, without an account.")},
              {"name": "approvers", "label": N_("People and groups"), "kind": "people", "default": [],
               "shown_when": {"who": ["signed_in"]}},
              {"name": "validity", "label": N_("Expires"), "kind": "switch", "default": False},
              {"name": "valid_for", "label": N_("Valid for"), "kind": "number", "default": 24,
               "shown_when": {"validity": [True]}},
              {"name": "valid_unit", "label": N_("Unit"), "kind": "choice", "choices": list(UNITS), "choice_labels": UNITS,
               "default": "hours", "shown_when": {"validity": [True]}},
              {"name": "reminder", "label": N_("Remind once"), "kind": "switch", "default": False},
              {"name": "remind_after", "label": N_("Remind after"), "kind": "number", "default": 4,
               "shown_when": {"reminder": [True]}},
              {"name": "remind_unit", "label": N_("Unit"), "kind": "choice", "choices": list(UNITS),
               "choice_labels": UNITS, "default": "hours", "shown_when": {"reminder": [True]}},
              {"name": "comment", "label": N_("A comment with the answer"), "kind": "switch", "default": False},
              {"name": "debug_answer", "label": N_("Answer when debugging"), "kind": "choice", "choices": list(ANSWERS),
               "choice_labels": ANSWERS, "default": "approved",
               "hint": N_("Only when debugging step by step: nothing is sent.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        params = ctx.node.get("params") or {}
        wake = ctx.wake
        if wake is None and getattr(ctx.run, "debug", False):  # step by step: pretend, send nothing
            return _go_on(ctx, {"reason": "answered", "answer": params.get("debug_answer") or "approved"})
        if wake is not None and wake.get("reason") in ("answered", "expired"):
            return _go_on(ctx, wake)
        return send_and_wait(ctx, params, {})


def send_and_wait(ctx: StepContext, params: dict[str, Any], extra: dict[str, Any]) -> Any:
    """What Approval and Form share (plans 35 and 49): the request opened once (its link), the message with the link
    sent through the channels ticked, the run waiting; woken to remind, the reminder sent once. `extra` goes into
    the request (Form: its kind and its form)."""
    wake = ctx.wake
    ticked, title, text = notify.message(ctx)
    if wake is not None:  # time to remind: once, a failure only said
        said, failed = notify.send(ctx, ticked, REMINDER + title, text + "\n\n" + ctx.kept["link"],
                                   kept_key="reminded")
        raise WaitForAnswer(said={**ctx.kept.get("said", {}), "reminder": _summary(said, failed)})
    if getattr(ctx.run, "called_waiting", False):
        raise StepFailed(CALLED_WAITING)
    found = problems(params)
    if found:
        raise StepFailed(found[0][1])
    if "link" not in ctx.kept:  # a Retry after a failed send keeps its request
        ctx.kept["link"] = ctx.run.request_approval({**_request(ctx, params), "title": title, "text": text,
                                                     **extra})
    said, failed = notify.send(ctx, ticked, title, text + "\n\n" + ctx.kept["link"], kept_key="sent")
    if len(failed) == len(ticked):
        raise StepFailed(notify.NOT_EVERY_CHANNEL, detail="; ".join(failed)[:500])
    ctx.kept["said"] = said
    raise WaitForAnswer(said=said)


def _request(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    signed_in = params.get("who") == "signed_in"
    return {"node_id": ctx.node["id"], "mode": "signed_in" if signed_in else "link",
            "approvers": _approvers(params) if signed_in else [],
            "comment_on": _on(params, "comment"),
            "valid_for": _period(params, "valid_for", "valid_unit") if _on(params, "validity") else None,
            "remind_after": _period(params, "remind_after", "remind_unit") if _on(params, "reminder") else None}


def _summary(said: dict[str, str], failed: list[str]) -> str:
    return "sent" if not failed else ("failed: " if len(failed) == len(said) else "partly: ") + "; ".join(failed)[:300]


def _go_on(ctx: StepContext, wake: dict[str, Any]) -> dict[str, list[Any]]:
    answer = wake.get("answer") if wake.get("reason") == "answered" else "expired"
    answer = answer if answer in ANSWERS else "expired"
    said = {"answer": answer, "by": wake.get("by"), "at": wake.get("at"), "comment": wake.get("comment")}
    return {answer: [{**item, "json": {**item.get("json", {}), "approval": said}} for item in ctx.items]}


STEPS: tuple[type[NodeType], ...] = (Approval,)
