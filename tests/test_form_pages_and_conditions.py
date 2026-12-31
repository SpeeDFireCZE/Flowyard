# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 44, Task 1 (the owner chose it on 4. 12.): a form in pages (a field of the kind page starts the next one) and
a field shown only when an earlier field has a value. Without JavaScript every page and field shows, and the
server applies the conditions: a hidden field is neither required nor taken."""
from __future__ import annotations

import html
import json
from pathlib import Path

import pytest

from flowyard import definitions
from flowyard.runs import form_sends
from tests._engine import definition, edge, node
from tests.test_form_pages import token
from tests.test_webhooks import deploy, runs


def field(kind, name, label=None, required=False, options=(), show_if=None):
    made = {"kind": kind, "label": label or name.title(), "name": name, "required": required, "hint": "",
            "options": list(options)}
    if show_if is not None:
        made["show_if"] = show_if
    return made


FIELDS = [field("choice", "who", "I am", True, ["person", "company"]),
          field("text", "company", "Company", True, show_if={"field": "who", "is": "company"}),
          field("page", "page_2", "Delivery"),
          field("checkbox", "gift", "It is a gift"),
          field("long_text", "card", "Card text", True, show_if={"field": "gift", "is": "on"})]
FORM = definition([node("f", "formTrigger", "Form", {"path": "order", "title": "Order", "fields": FIELDS}),
                   node("s", "set", "Set", {"fields": [{"name": "seen", "value": "1"}]}, 200)], [edge("f", "s")])


def test_pages_and_conditions_fit_the_definition():
    assert not definitions.check(FORM, full=True)[0]


@pytest.mark.parametrize("show_if", [{"field": "card"}, {"field": "nobody", "is": "x"}, {"field": "company", "is": "x"},
                                     {"field": "page_2", "is": "x"}, "who"])
def test_a_condition_names_an_earlier_field_with_a_value(show_if):
    fields = [field("text", "early", show_if=show_if), *FIELDS]  # each field it names comes after it
    made = definition([node("f", "formTrigger", "Form", {"path": "order", "fields": fields})], [])
    assert definitions.check(made, full=True)[0], show_if


def test_a_hidden_field_is_neither_required_nor_taken():
    values, problems = form_sends.values_of(FIELDS, {"who": "person", "company": "ACME", "card": "Hi"}, set())
    assert problems == {} and values == {"who": "person", "gift": False}
    values, problems = form_sends.values_of(FIELDS, {"who": "company", "gift": "on"}, set())
    assert set(problems) == {"company", "card"}
    values, problems = form_sends.values_of(FIELDS, {"who": "company", "company": "ACME", "gift": "on",
                                                     "card": "Hi"}, set())
    assert problems == {} and values == {"who": "company", "company": "ACME", "gift": True, "card": "Hi"}


def test_the_page_shows_its_pages_and_conditions(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    page = client.get("/form/order").text
    assert page.count("data-form-page=") == 2 and "Delivery" in page
    assert 'data-show-field="who"' in page and 'data-show-is="company"' in page
    assert '<script src="/static/js/form.js' in page
    sent = client.post("/form/order", data={"csrf_token": token(client, "/form/order"), "who": "person",
                                            "company": "ignored"})
    assert sent.status_code == 303
    (run,) = runs(client)
    assert run.status == "queued"


def test_a_refused_send_names_the_page_of_its_first_problem(world):
    client, people, ids = world
    deploy(client, people, ids, FORM)
    sent = client.post("/form/order", data={"csrf_token": token(client, "/form/order"), "who": "person",
                                            "gift": "on"})
    assert sent.status_code == 422
    assert 'data-first-problem-page="1"' in sent.text and "Fill this in." in html.unescape(sent.text)


# Plan 76 (the owner, 11. 12. 2026): a field shown by a condition on an earlier field: one set of cases for the server
# and the page; a condition without operator is equals, as every form of before.
def _form_cases():
    return json.loads((Path(__file__).resolve().parents[1] / "flowyard/static/js/form_conditions.cases.json")
                      .read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize(("operator", "value", "wanted", "shown"), _form_cases())
def test_a_field_is_shown_by_its_condition(operator, value, wanted, shown):
    from flowyard import form_conditions

    assert form_conditions.shown({"field": "x", "operator": operator, "is": wanted}, value) is shown


def test_the_page_shows_a_field_by_its_condition_as_the_server_does():
    """Both were to read the cases, and only the server did (plan 95)."""
    import quickjs

    page = (Path(__file__).resolve().parents[1] / "flowyard/static/js/form.js").read_text(encoding="utf-8")
    inside = page[page.index("  function shaped("):page.index("  function applyConditions(")]
    asked = quickjs.Context()
    asked.eval(inside)
    for operator, value, wanted, shown in _form_cases():
        assert asked.eval(f"holds({json.dumps(operator)}, {json.dumps(value)}, {json.dumps(wanted)})") is shown, (operator, value, wanted)


def test_conditions_of_a_form_are_checked_and_taken():
    fields = [field("text", "vat", "VAT number"),
              field("text", "country", "Country", True, show_if={"field": "vat", "operator": "starts_with",
                                                                  "is": "CZ"}),
              field("text", "note", "Note", True, show_if={"field": "vat", "operator": "is_empty", "is": ""})]
    made = definition([node("f", "formTrigger", "Form", {"path": "order", "fields": fields})], [])
    assert not [one for one in definitions.check(made, full=True)[0] if one.node_id == "f"]
    values, problems = form_sends.values_of(fields, {"vat": "CZ123", "country": "Czechia"}, set())
    assert problems == {} and values == {"vat": "CZ123", "country": "Czechia"}
    values, problems = form_sends.values_of(fields, {"vat": ""}, set())
    assert set(problems) == {"note"}
    fields[1]["show_if"]["operator"] = "bigger"
    assert [one.field for one in definitions.check(made, full=True)[0] if one.node_id == "f"] == ["fields"]
