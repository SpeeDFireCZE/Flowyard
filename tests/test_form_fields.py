# SPDX-License-Identifier: AGPL-3.0-or-later
"""What of a form's fields does not fit is told by the field and the reason (audit of 24. 12. 2026, area A13: "This value
does not fit here." stood under a whole form for a no-break space somebody had pasted into one label), and the fields the
editor makes of what is typed fit."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from flowyard import definitions, form_fields, i18n
from tests._engine import definition, node

SETTINGS = Path(__file__).resolve().parents[1] / "frontend" / "src" / "settings"


def field(name="who", **more):
    return {"kind": "text", "label": "Who", "name": name, "required": False, "hint": "", "options": [], **more}


def said(*fields):
    """What a save to UAT says of a form of these fields."""
    flow = definition([node("f", "formTrigger", "Form", {"path": "ask", "fields": list(fields)})], [])
    errors, _warnings = definitions.check(flow, full=False)
    assert all(problem.field == "fields" for problem in errors)
    return [i18n.translate_with(problem.message, None, **problem.values) for problem in errors]


def test_what_does_not_fit_is_told_by_the_field_s_name():
    fine = field()
    assert said(fine) == []
    assert said(fine, field("price", label="5\u00a0000")) == [
        "The field price: its label has more than 200 characters, or one that nobody sees."]
    assert said(field("price", hint="x" * 501)) == [
        "The field price: its hint has more than 500 characters, or one that nobody sees."]
    assert "an option" in said(field("price", kind="choice", options=["a", "b\n"]))[0]
    assert "the value it is shown by" in said(fine, field("price", show_if={"field": "who", "is": "y" * 201}))[0]
    assert said(field("form_page")) == ["The field form_page: Flowyard uses this name itself. Choose another one."]
    assert said(*(field(f"n{number}") for number in range(51))) == ["A form has at most 50 fields, and a choice 100 options."]


@pytest.mark.parametrize("wrong", [{"extra": 1}, {"kind": "color"}, {"required": "yes"}, {"name": "Who"}, {"name": 7}, {"label": None},
                                   {"options": "a"}, {"options": [1]}, {"show_if": {"field": "x"}}, {"show_if": 5},
                                   {"show_if": {"field": "x", "is": "", "operator": "like"}}])
def test_what_no_editor_writes_does_not_fit(wrong):
    assert said({**field(), **wrong}) == ["This value does not fit here."]
    assert not form_fields.fit(["x"]) and not form_fields.fit(None)


def test_what_is_typed_in_the_editor_fits():
    cases = json.loads((SETTINGS / "formFields.cases.json").read_text(encoding="utf-8"))["cases"]
    assert cases and all(said(made) == [] for _typed, made in cases)


def test_the_editor_knows_the_names_flowyard_uses_itself():
    source = (SETTINGS / "formFields.js").read_text(encoding="utf-8")
    listed = re.search(r"const RESERVED = \[(.*?)\];", source, re.DOTALL).group(1)
    assert set(re.findall(r'"([^"]+)"', listed)) == form_fields.RESERVED_NAMES


def test_a_long_text_says_how_long_it_may_be():
    def errors(**params):
        mail = node("m", "sendEmail", "Mail", {"to": "mia@example.com", **params})
        return [(one.field, i18n.translate_with(one.message, None, **one.values))
                for one in definitions.check(definition([mail], []), full=False)[0]]
    assert errors(text="x" * 10_001) == [("text", "At most 10000 characters.")]
    assert errors(html="x" * 10_001) == []  # a newsletter's HTML
    assert errors(html="x" * 100_001) == [("html", "At most 100000 characters.")]
