# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a form's send becomes (runs/form_sends.values_of; audit of 24. 12. 2026): a long text whole, a number as it was
meant or not at all, an e-mail address judged at once however long it is, and a refused form with every answer given."""
from __future__ import annotations

import html
import re
import time

import pytest

from flowyard.runs import form_sends
from tests._engine import definition, edge, node
from tests._speed import slower
from tests._world import build
from tests.test_fill_pages import waiting
from tests.test_form_pages import token
from tests.test_webhooks import deploy, runs


def _field(kind, name="x", **more):
    return {"kind": kind, "label": name, "name": name, "required": False, "hint": "", "options": [], **more}


def _value(kind, text):
    values, problems = form_sends.values_of([_field(kind)], {"x": text}, set())
    return problems.get("x") or values.get("x")


def test_an_email_address_is_judged_at_once_however_long_it_is():
    """`a@` and 20 000 dots took 2.5 s, in which nothing else of the server went on."""
    before = time.perf_counter()
    assert _value("email", "a@" + "." * 200_000 + "@") == form_sends.NOT_AN_EMAIL
    assert time.perf_counter() - before < 0.5 * slower()
    assert _value("email", "a" * 243 + "@example.co") == "a" * 243 + "@example.co"  # 254 characters, the most there are
    assert _value("email", "a" * 244 + "@example.co") == form_sends.NOT_AN_EMAIL


def test_a_long_text_reaches_the_workflow_whole():
    """It was cut at 20 000 characters without a word."""
    assert _value("long_text", "x" * 30_000) == "x" * 30_000


@pytest.mark.parametrize(("typed", "number"), [
    ("12", 12), ("-3", -3), ("+4", 4), ("3.14", 3.14), ("3,14", 3.14), ("0,125", 0.125), ("1.5", 1.5), (" 7 ", 7),
    ("1 500", 1500), ("1 234 567,5", 1234567.5), ("1234,567", 1234.567), (",5", 0.5), ("5.", 5.0)])
def test_a_number_is_read_as_it_is_written(typed, number):
    found = _value("number", typed)
    assert found == number and type(found) is type(number)


@pytest.mark.parametrize("typed", [
    "10,000", "1,234,567", "1,234.50", "1.234,50", "-2,500",  # a comma of thousands or of decimals: nobody can tell
    "1_000", "1e3", "inf", "nan", "two", "1 50", "--1", "", "1" * 400 + ".5"])
def test_a_number_that_could_mean_two_things_is_asked_for_again(typed):
    """`10,000` was taken as 10."""
    assert _value("number", typed) == (form_sends.NOT_A_NUMBER if typed else None)


CHOICES = ["Sales", "R&D", "Men's wear", '"Other"', "a < b"]


def _form(*fields, **params):
    return definition([node("f", "formTrigger", "Form", {"path": "orders", "title": "Order", "fields": list(fields), **params}),
                       node("s", "set", "Set", {"fields": [{"name": "seen", "value": "1"}]}, 200)], [edge("f", "s")])


@pytest.mark.parametrize("chosen", CHOICES)
def test_a_refused_form_still_has_the_choice_that_was_made(client, chosen):
    people, ids = build(client.app.state.database)
    deploy(client, people, ids, _form(_field("choice", "department", options=CHOICES), _field("text", "why", required=True)))
    refused = client.post("/form/orders", data={"csrf_token": token(client, "/form/orders"), "department": chosen, "why": ""})
    assert refused.status_code == 422 and runs(client) == []
    assert [html.unescape(one) for one in re.findall(r'<option value="([^"]*)" selected>', refused.text)] == [chosen]


def test_who_filled_a_form_a_run_waits_for_reads_no_word_of_an_approval(client):
    _people, ids = build(client.app.state.database)
    _run_id, filled = waiting(client, ids)
    found = re.search(r'name="csrf_token" value="([^"]+)"', client.get(f"/fill/{filled}").text).group(1)
    thanks = client.post(f"/fill/{filled}", data={"csrf_token": found, "city": "Brno"})
    for page in (thanks, client.get(f"/fill/{filled}"), client.get("/fill/nonsense")):
        assert "<h1>Form</h1>" in page.text and "Approval" not in page.text
