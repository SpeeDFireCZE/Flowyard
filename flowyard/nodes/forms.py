# SPDX-License-Identifier: AGPL-3.0-or-later
"""Form start and Form ending (spec 2026-11-30-flowyard-web-forms-design.md; plan 29): Form start is a trigger whose
page of fields Flowyard serves at /form/<path> (/form-uat/, /form-test/); a send runs the workflow with the values
by name. Form ending, anywhere in the flow, sets what the person sees once the run reaches it: a page (a title and a
text with the run's data, shown as text, and Start again) or a redirect. The first Form ending of a form's run
decides (as Respond to webhook); others, and any in a run no form started, pass their items on. Designed for
Flowyard (clean room)."""
from __future__ import annotations

from typing import Any

from ..i18n_keys import N_
from .base import NodeType, StepContext

CAPTCHAS = {"none": N_("None#check"), "check": N_("A check in the visitor's browser (no other service)"),
            "turnstile": N_("Cloudflare Turnstile")}
FIELD_KINDS = ("text", "long_text", "number", "email", "date", "choice", "checkbox", "file",
               "page")  # page: the next page of the form starts here, its label the page's title (plan 44)
NO_VALUE_KINDS = ("page", "file")  # a condition never names one (they have no value to compare)
AUTH = ("none", "password", "users")
MAX_FIELDS = 50
MAX_LABEL = 200
MAX_OPTIONS = 100
MAX_HINT = 500


class FormTrigger(NodeType):
    type = "formTrigger"
    label = N_("Form start")
    description = N_("Starts the workflow when a person sends a web form whose fields you set.")
    group = "trigger"
    inputs = ()
    params = [
        {"name": "path", "label": N_("Path"), "kind": "text", "default": "", "required": True,
         "hint": N_("The form's address: /form/<path> in production, /form-uat/<path> in UAT.")},
        {"name": "title", "label": N_("Title"), "kind": "text", "default": ""},
        {"name": "description", "label": N_("Description"), "kind": "text", "default": "", "lines": 4},
        {"name": "fields", "label": N_("Fields"), "kind": "form_fields", "default": []},
        {"name": "send_label", "label": N_("Label of Send"), "kind": "text", "default": "",
         "hint": N_("Empty: Send, in the visitor's language.")},
        {"name": "auth", "label": N_("Who may fill it in"), "kind": "choice", "choices": list(AUTH),
         "choice_labels": {"none": N_("Anybody with its address"), "password": N_("Who knows a name and password"),
                           "users": N_("Flowyard's users who may run the workflow")}, "default": "none"},
        # that a person sends it (plan 44; the owner, 4. 12.: the form's author chooses)
        {"name": "captcha", "label": N_("Check that a person sends it"), "kind": "choice",
         "choices": list(CAPTCHAS), "choice_labels": CAPTCHAS, "default": "none",
         "hint": N_("The check in the browser needs no other service; Turnstile is Cloudflare's.")},
        {"name": "turnstile_site_key", "label": N_("Turnstile's site key"), "kind": "text", "default": "",
         "shown_when": {"captcha": ["turnstile"]}, "hint": N_("From Cloudflare's dashboard; the secret key is a "
                                                             "credential of the kind Secret.")},
    ]
    credential_slots = [{"name": "turnstile", "label": N_("Turnstile's secret key"), "types": ["secret"],
                         "shown_when": {"captcha": ["turnstile"]}}]


class FormEnding(NodeType):
    type = "formEnding"
    label = N_("Form ending")
    description = N_("Sets what the person who sent the form sees once the run gets here: a page or a redirect.")
    group = "action"
    params = [
        {"name": "mode", "label": N_("Then"), "kind": "choice", "choices": ["page", "redirect"],
         "choice_labels": {"page": N_("Show a page"), "redirect": N_("Go to an address")}, "default": "page"},
        {"name": "title", "label": N_("Title"), "kind": "text", "default": "", "shown_when": {"mode": ["page"]}},
        {"name": "text", "label": N_("Text"), "kind": "text", "default": "", "lines": 6, "shown_when": {"mode": ["page"]},
         "hint": N_("Shown as text, its lines kept; {{ }} takes the run's data.")},
        {"name": "start_again", "label": N_("Offer Start again"), "kind": "switch", "default": True,
         "shown_when": {"mode": ["page"]}},
        {"name": "start_again_label", "label": N_("Label of Start again"), "kind": "text", "default": "",
         "shown_when": {"mode": ["page"]}, "hint": N_("Empty: Start again, in the visitor's language.")},
        {"name": "url", "label": N_("Address"), "kind": "text", "default": "", "shown_when": {"mode": ["redirect"]},
         "hint": N_("http:// or https:// only.")},
    ]

    @staticmethod
    def run_batch(ctx: StepContext) -> Any:
        if ctx.run.respond is not None and getattr(ctx.run, "form_run", False) and ctx.items:
            ctx.run.respond({"form": FormEnding.answer(ctx)})
        return {"main": list(ctx.items)}

    @staticmethod
    def answer(ctx: StepContext) -> dict[str, Any]:
        """What the first item makes of the step's settings: a page or a redirect (checked when it is shown)."""
        def text(name: str) -> str:
            value = ctx.param(name, 0)
            return "" if value is None else str(value)

        if ctx.param("mode", 0) == "redirect":
            return {"mode": "redirect", "url": text("url").strip()}
        return {"mode": "page", "title": text("title"), "text": text("text"),
                "start_again": ctx.param("start_again", 0) not in (False, "false"), "label": text("start_again_label")}


STEPS: tuple[type[NodeType], ...] = (FormTrigger, FormEnding)
