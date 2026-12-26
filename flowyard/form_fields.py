# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fields of a form (a param of kind form_fields; plan 29) as the check of a definition reads them: whether they fit,
what in them does not, by the field's own name (audit of 24. 12. 2026: "This value does not fit here." for a whole form,
for a no-break space somebody pasted into one label), and what a form still lacks."""
from __future__ import annotations

import re
from typing import Any

from . import form_conditions
from .i18n_keys import N_
from .nodes import forms

FORM_NEEDS_A_FIELD = N_("A form needs a field.")
CHOICE_NEEDS_OPTIONS = N_("A choice needs its options.")
FIELD_NAMED_TWICE = N_("Two fields are named {name}.")
SHOW_IF_EARLIER = N_("The field {name} is shown by a field before it that has a value.")
TOO_MANY = N_("A form has at most {fields} fields, and a choice {options} options.")
BAD_TEXT = N_("The field {name}: {what_label} has more than {count} characters, or one that nobody sees.")
RESERVED = N_("The field {name}: Flowyard uses this name itself. Choose another one.")
WORDS = {"label": N_("its label"), "hint": N_("its hint"), "options": N_("an option"), "is": N_("the value it is shown by")}
FIELD_NAME = re.compile(r"[a-z0-9_]{1,64}")
# names a form's send or its item uses itself (review of plan 29, 5); frontend/src/settings/formFields.js has the same
RESERVED_NAMES = frozenset({"csrf_token", "form_page", "form_step", "submitted_by", "_files",
                            "pow_challenge", "pow_signature", "pow_nonce"})  # the browser's check (plan 44)
KEYS = {"kind", "label", "name", "required", "hint", "options"}


def _text(found: Any, longest: int) -> bool:
    return isinstance(found, str) and len(found) <= longest and found.isprintable()


def _name(found: Any) -> bool:
    return isinstance(found, str) and FIELD_NAME.fullmatch(found) is not None


def _condition(found: Any) -> bool:  # plan 44: shown by an earlier field's value; plan 76: by a condition
    return isinstance(found, dict) and set(found) - {"operator"} == {"field", "is"} \
        and found.get("operator", "equals") in form_conditions.FORM_CONDITIONS and _name(found["field"]) \
        and isinstance(found["is"], str)


def _shape(field: Any) -> bool:
    """A field as the editor writes it, whatever its texts say."""
    return isinstance(field, dict) and set(field) - {"show_if"} == KEYS and field["kind"] in forms.FIELD_KINDS \
        and all(isinstance(field[key], str) for key in ("label", "hint")) and _name(field["name"]) \
        and isinstance(field["required"], bool) and isinstance(field["options"], list) \
        and all(isinstance(option, str) for option in field["options"]) and ("show_if" not in field or _condition(field["show_if"]))


def misfit(value: Any) -> tuple[str, dict[str, Any]] | None:
    """What does not fit in fields of the right shape: the sentence and its values; None when all fits, or for no
    fields at all."""
    if not isinstance(value, list) or not all(_shape(field) for field in value):
        return None
    if len(value) > forms.MAX_FIELDS or any(len(field["options"]) > forms.MAX_OPTIONS for field in value):
        return TOO_MANY, {"fields": forms.MAX_FIELDS, "options": forms.MAX_OPTIONS}
    for field in value:
        if field["name"] in RESERVED_NAMES:
            return RESERVED, {"name": field["name"]}
        texts = [("label", field["label"], forms.MAX_LABEL), ("hint", field["hint"], forms.MAX_HINT),
                 *(("options", option, forms.MAX_LABEL) for option in field["options"]),
                 ("is", field.get("show_if", {}).get("is", ""), forms.MAX_LABEL)]
        for what, text, longest in texts:
            if not _text(text, longest):
                return BAD_TEXT, {"name": field["name"], "what_label": WORDS[what], "count": longest}
    return None


def fit(value: Any) -> bool:
    """A form's fields as the editor writes them, within the limits of a form."""
    return isinstance(value, list) and all(_shape(field) for field in value) and misfit(value) is None


def unfinished(fields: Any) -> list[tuple[str, dict[str, Any]]]:
    """What a form still lacks, unfinished in UAT, refused in production, as a Webhook's path: a field, a choice's
    options, a name of its own for each field, a condition on a field before it."""
    if not isinstance(fields, list) or not fields:
        return [(FORM_NEEDS_A_FIELD, {})]
    fields = [field for field in fields if isinstance(field, dict)]
    found: list[tuple[str, dict[str, Any]]] = []
    if any(field.get("kind") == "choice" and not field.get("options") for field in fields):
        found.append((CHOICE_NEEDS_OPTIONS, {}))
    names = [field.get("name") for field in fields if isinstance(field.get("name"), str)]
    found += [(FIELD_NAMED_TWICE, {"name": name}) for name in sorted({name for name in names if names.count(name) > 1})]
    earlier: dict[str, str] = {}  # a condition names an earlier field that has a value (plan 44)
    for one in fields:
        shown_if = one.get("show_if")
        if isinstance(shown_if, dict) and earlier.get(shown_if.get("field"), "page") in forms.NO_VALUE_KINDS:
            found.append((SHOW_IF_EARLIER, {"name": str(one.get("name"))}))
        if isinstance(one.get("name"), str):
            earlier[one["name"]] = str(one.get("kind"))
    return found
