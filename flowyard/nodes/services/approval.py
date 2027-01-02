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
from ...whole_numbers import is_number
from ..base import NodeType, StepContext
from . import notify

WHO = {"link": N_("Anyone with the link"), "signed_in": N_("Signed-in people I choose")}
UNITS = {"hours": N_("Hours"), "days": N_("Days")}
HOURS_OF = {"hours": 1, "days": 24}
ANSWERS = {"approved": N_("Approved"), "rejected": N_("Rejected"), "expired": N_("Expired")}
LONGEST = 30 * 24  # hours
CALLED_WAITING = N_("A workflow called with Wait for it cannot wait for an approval.")
BAD_VALIDITY = N_("Valid for 1 hour to 30 days.")
BAD_REMINDER = N_("Remind after 1 hour or more, and before the request expires.")
NO_APPROVERS = N_("Choose the people or groups who may answer.")
NOT_REMINDED = N_("{channel} did not take the reminder: {why_said}")
REMINDER = "Reminder: "  # before the title of the reminder (in the message, as the author wrote the rest)
VALID, REMIND = ("validity", "valid_for", "valid_unit"), ("reminder", "remind_after", "remind_unit")


def _hours(params: dict[str, Any], switch: str, number: str, unit: str) -> int | None:
    """The hours of a period of the step's params: 0 when it is no whole number, None when its switch is off, or its number
    an expression, which only a run knows (_worked_out)."""
    value = params.get(number)
    if not params.get(switch) or isinstance(value, str):
        return None
    return int(value) * HOURS_OF.get(str(params.get(unit)), 1) if is_number(value) and value == int(value) else 0


def _approvers(params: dict[str, Any]) -> list[str]:
    return [one for one in params.get("approvers") or [] if isinstance(one, str)]


def problems(params: dict[str, Any]) -> list[tuple[str, str]]:
    """(param, sentence) for each setting out of its range (flowyard.definitions and the step itself)."""
    found: list[tuple[str, str]] = []
    valid, remind = _hours(params, *VALID), _hours(params, *REMIND)
    if valid is not None and not 1 <= valid <= LONGEST:
        found.append(("valid_for", BAD_VALIDITY))
    if remind is not None and not (1 <= remind <= LONGEST and (valid is None or remind < valid)):
        found.append(("remind_after", BAD_REMINDER))
    if params.get("who") == "signed_in" and not _approvers(params):
        found.append(("approvers", NO_APPROVERS))
    return found


def _worked_out(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    """The step's params with the numbers of its periods as the first item gives them (plan 96)."""
    return {**params, **{number: ctx.param(number) for switch, number, _unit in (VALID, REMIND) if params.get(switch)}}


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
              {"name": "valid_for", "label": N_("Valid for"), "kind": "number", "range": (1, LONGEST, BAD_VALIDITY), "whole": True,
               "unit": {"param": "valid_unit", "of": HOURS_OF}, "default": 24,
               "shown_when": {"validity": [True]}},
              {"name": "valid_unit", "label": N_("Unit"), "kind": "choice", "choices": list(UNITS), "choice_labels": UNITS,
               "default": "hours", "shown_when": {"validity": [True]}},
              {"name": "reminder", "label": N_("Remind once"), "kind": "switch", "default": False},
              {"name": "remind_after", "label": N_("Remind after"), "kind": "number", "range": (1, LONGEST, BAD_REMINDER), "whole": True,
               "unit": {"param": "remind_unit", "of": HOURS_OF}, "default": 4,
               "shown_when": {"reminder": [True]}},
              {"name": "remind_unit", "label": N_("Unit"), "kind": "choice", "choices": list(UNITS),
               "choice_labels": UNITS, "default": "hours", "shown_when": {"reminder": [True]}},
              {"name": "comment", "label": N_("A comment with the answer"), "kind": "switch", "default": False},
              {"name": "debug_answer", "label": N_("Answer when debugging"), "kind": "choice", "choices": list(ANSWERS),
               "choice_labels": ANSWERS, "default": "approved",
               "hint": N_("Only when you run to a step or with pinned data in the editor: nothing is sent. A test call of the whole workflow asks for real.")}]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        params = ctx.node.get("params") or {}
        if ctx.wake is None and ctx.run.debug:  # step by step: pretend, send nothing
            return _go_on(ctx, {"reason": "answered", "answer": params.get("debug_answer") or "approved"})
        ended = how_it_ended(ctx)
        return _go_on(ctx, ended) if ended else send_and_wait(ctx, params, {})


def how_it_ended(ctx: StepContext) -> dict[str, Any] | None:
    """The wake of a request that was answered or expired, None while there is none or it only reminds. The step has its
    record now: which channels did not take the request or its reminder is said in its console."""
    if ctx.wake is None or ctx.wake.get("reason") not in ("answered", "expired"):
        return None
    ctx.log(ctx.kept.get("unsent") or [])
    return ctx.wake


def send_and_wait(ctx: StepContext, params: dict[str, Any], extra: dict[str, Any]) -> Any:
    """What Approval and Form share (plans 35 and 49): the request opened once (its link), the message with the link
    sent through the channels ticked, the run waiting; woken to remind, the reminder sent once. `extra` goes into
    the request (Form: its kind and its form)."""
    ticked, title, text = notify.message(ctx)
    if ctx.wake is not None:  # time to remind: once, a failure only said (how_it_ended)
        _said, failed = notify.send(ctx, ticked, REMINDER + title, text + "\n\n" + ctx.kept["link"], kept_key="reminded")
        ctx.kept["unsent"] = [*(ctx.kept.get("unsent") or []), *notify.lines(failed, NOT_REMINDED)]
        raise WaitForAnswer()
    if ctx.run.called_waiting:
        raise StepFailed(CALLED_WAITING)
    params = _worked_out(ctx, params)
    found = problems(params)
    if found:
        raise StepFailed(found[0][1])
    if "link" not in ctx.kept:  # a Retry after a failed send keeps its request
        ctx.kept["link"] = ctx.run.request_approval({**_request(ctx, params), "title": title, "text": text,
                                                     **extra})
    _said, failed = notify.send(ctx, ticked, title, text + "\n\n" + ctx.kept["link"], kept_key="sent")
    if len(failed) == len(ticked):
        raise notify.not_sent(failed)
    ctx.kept["unsent"] = notify.lines(failed)
    raise WaitForAnswer()


def _request(ctx: StepContext, params: dict[str, Any]) -> dict[str, Any]:
    signed_in = params.get("who") == "signed_in"
    valid, remind = (hours and timedelta(hours=hours) for hours in (_hours(params, *VALID), _hours(params, *REMIND)))
    return {"node_id": ctx.node["id"], "mode": "signed_in" if signed_in else "link",
            "approvers": _approvers(params) if signed_in else [], "comment_on": bool(params.get("comment")),
            "valid_for": valid, "remind_after": remind}


def _go_on(ctx: StepContext, wake: dict[str, Any]) -> dict[str, list[Any]]:
    answer = wake.get("answer") if wake.get("reason") == "answered" else "expired"
    answer = answer if answer in ANSWERS else "expired"
    said = {"answer": answer, "by": wake.get("by"), "at": wake.get("at"), "comment": wake.get("comment")}
    return {answer: [{**item, "json": {**item.get("json", {}), "approval": said}} for item in ctx.items]}


STEPS: tuple[type[NodeType], ...] = (Approval,)
