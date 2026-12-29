# SPDX-License-Identifier: AGPL-3.0-or-later
"""The steps of data, files and flow (audit of 24. 12. 2026, area A6): what they are given they read as it is written, no
item, field or file is lost without a word, and what a stranger sends takes neither the server's memory nor its time."""
from __future__ import annotations

import base64
import gc
import gzip
import io
import json
import os
import resource
import subprocess
import time
import zipfile

import pytest

from flowyard import definitions
from flowyard.engine import StepFailed, walk
from flowyard.engine.numbers import amounts
from flowyard.nodes import REGISTRY, code, markup, values
from flowyard.nodes.conditions import compare
from tests._engine import MemoryFiles, context, definition, edge, node
from tests._speed import slower


def run(kind, params, items=None, *, other=None, files=None, settings=None, credentials=None, **more):
    """(outcome, the step's record) of one step over the items (`other`: those of a second input)."""
    made = [node("m", "manualTrigger", "Start"), dict(node("s", kind, "Step", params, 200, settings=settings), credentials=credentials or {})]
    edges = [edge("m", "s") | {"input": REGISTRY[kind].inputs[0]}]
    if other is not None:
        made.append(node("b", "code", "Other", {"code": f"return {json.dumps(other)};"}, 100))
        edges += [edge("m", "b"), edge("b", "s") | {"input": REGISTRY[kind].inputs[1]}]
    records = {}
    outcome = walk.run(definition(made, edges), start_node_id="m", first_items=[{"json": {}}] if items is None else items,
                       context=context(**{"files": files, "store_bytes": 2**30, **more}), on_step=lambda record: records.update({record.node_id: record}))
    return outcome, records.get("s")


def rows(*data):
    return [{"json": one} for one in data]


def out(kind, params, items=None, *, output="main", **more):
    """What the step gives, its data only."""
    outcome, record = run(kind, params, items, **more)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    return [one["json"] for one in record.outputs[output]]


def why(kind, params, items=None, **more):
    """The sentence of a step that fails, filled in."""
    outcome, record = run(kind, params, items, **more)
    assert outcome.status == "error"
    from flowyard.engine import StepFailed

    return StepFailed(record.error["message"], **record.error["values"]).words()


def peak():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


# --- fields with dots in their names ----------------------------------------------------------------------------------

INVOICES = rows({"č. faktury": "F1", "Cena vč. DPH": "10"}, {"č. faktury": "F2", "Cena vč. DPH": "30"},
                {"č. faktury": "F3", "Cena vč. DPH": "20"})


def test_a_field_whose_name_has_a_dot_is_a_field():
    """Remove duplicates threw all invoices but one away, a sum was 0, and nothing said so."""
    assert len(out("removeDuplicates", {"compare": "fields", "fields": "č. faktury"}, INVOICES)) == 3
    price = [{"field": "Cena vč. DPH", "direction": "desc"}]
    assert [one["č. faktury"] for one in out("sort", {"order": price}, INVOICES)] == ["F2", "F3", "F1"]
    assert out("summarize", {"group_by": "", "sums": [{"operation": "sum", "field": "Cena vč. DPH"}]}, INVOICES) == \
        [{"sum_Cena vč. DPH": 60}]
    assert out("renameKeys", {"pairs": [{"name": "Cena vč. DPH", "value": "price"}]}, INVOICES[:1]) == \
        [{"č. faktury": "F1", "price": "10"}]
    joined = out("merge", {"mode": "field", "field": "č. faktury"}, INVOICES, other=[{"č. faktury": "F2", "paid": True}])
    assert joined == [{"č. faktury": "F2", "Cena vč. DPH": "30", "paid": True}]


def test_what_one_step_names_the_next_one_reads():
    orders = rows({"body": {"customer": "small", "amount": 1}}, {"body": {"customer": "big", "amount": 1000}},
                  {"body": {"customer": "middle", "amount": 50}})
    sums = out("summarize", {"group_by": "body.customer", "sums": [{"operation": "sum", "field": "body.amount"}]}, orders)
    best = out("sort", {"order": [{"field": "sum_body.amount", "direction": "desc"}]}, rows(*sums))
    assert best[0] == {"body.customer": "big", "sum_body.amount": 1000}


def test_a_feed_with_a_namespace_is_split_out():
    feed = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>1</id></entry><entry><id>2</id></entry></feed>'
    [made] = out("xml", {"field": "data", "into": "data"}, rows({"data": feed}))
    atom = "{http://www.w3.org/2005/Atom}"
    entries = out("splitOut", {"field": f"data.{atom}feed.{atom}entry", "keep_other": False}, rows(made))
    assert entries == [{f"{atom}id": "1"}, {f"{atom}id": "2"}]


@pytest.mark.parametrize(("data", "name", "value"), [
    ({"a.b": 1, "a": {"b": 2}}, "a.b", 1), ({"a": {"b.c": 3}}, "a.b.c", 3), ({"a.b": {"c": 4}}, "a.b.c", 4),
    ({"a.b": 5, "a": {"b": {"c": 6}}}, "a.b.c", 6), ({"a": {"b": 7}}, "a.b", 7), ({"č.": 8}, "č.", 8)])
def test_the_longest_name_that_is_there_goes_first(data, name, value):
    assert out("summarize", {"group_by": "", "sums": [{"operation": "sum", "field": name}]}, rows(data)) == \
        [{f"sum_{name}": value}]


def test_a_value_goes_back_to_the_field_it_is_in():
    assert out("set", {"fields": [{"name": "unit.price", "value": "2"}, {"name": "new.one", "value": "x"}], "keep_others": True},
               rows({"unit.price": 1})) == [{"unit.price": "2", "new": {"one": "x"}}]


def test_a_name_nobody_has_is_said():
    outcome, record = run("sort", {"order": [{"field": "emial", "direction": "asc"}]}, rows({"email": "a"}))
    assert outcome.status == "success"
    assert record.log == [{"message": "No item has the field “{field}”.", "values": {"field": "emial"}}]
    assert "emial" in why("removeDuplicates", {"compare": "fields", "fields": "emial"}, rows({"email": "a"}, {"email": "b"}))


# --- numbers, codes, texts, yes and no --------------------------------------------------------------------------------

def test_long_numbers_are_exact():
    """Merge gave Bob's order Ann's card."""
    ann, bob = "202612240000000123", "202612240000000124"
    cards = [{"order": ann, "card": "Ann's"}, {"order": bob, "card": "Bob's"}]
    assert out("merge", {"mode": "field", "field": "order"}, rows({"order": bob, "who": "Bob"}), other=cards) == \
        [{"order": bob, "who": "Bob", "card": "Bob's"}]
    ids = rows(*({"id": 1145141919810893001 + number} for number in (1, 2, 0)))
    assert out("summarize", {"sums": [{"operation": "max", "field": "id"}]}, ids) == [{"max_id": 1145141919810893003}]
    assert [one["id"] % 10 for one in out("sort", {"order": [{"field": "id", "direction": "asc"}]}, ids)] == [1, 2, 3]
    assert compare("greater", 1145141919810893003, 1145141919810893002) and not compare("equals", int(ann), bob)


@pytest.mark.parametrize(("one", "other", "meet"), [
    ("007", "7", False), ("12E3", "12000", False), ("1_0", "10", False), (42, "42", True), (" 42 ", 42, True),
    (42.0, "42", True), (True, "true", True), (1, True, False), ("1.10", "1.1", False), ("a", "a", True), (None, None, False),
    ("", "", False), ({"a": 1}, {"a": 1}, True)])
def test_what_meets_as_a_key(one, other, meet):
    made = out("merge", {"mode": "field", "field": "k"}, rows({"k": one, "a": 1}), other=[{"k": other, "b": 2}])
    assert bool(made) is meet
    same = out("compare", {"keys": "k", "fields": ""}, rows({"k": one}), other=[{"k": other}], output="only_a")
    assert bool(same) is not meet


@pytest.mark.parametrize(("operator", "left", "right", "holds"), [
    ("contains", True, "true", True), ("starts_with", {"a": 1}, '{"a"', True), ("equals", {"a": True}, {"a": 1}, False),
    ("equals", {"a": 1}, {"a": "1"}, True), ("equals", "007", 7, True), ("equals", "007", "7", False), ("greater", 10**400, 1, True)])
def test_conditions_read_every_value_the_same_way(operator, left, right, holds):
    assert compare(operator, left, right) is holds


def test_a_comparison_that_cannot_be_says_what_it_compared():
    assert why("if", {"conditions": [{"left": "{{ json.missing }}", "operator": "greater", "right": "1"}]}) == \
        "“” and “1” cannot be compared with “is greater than”."


def test_a_sum_leaves_nothing_out_without_a_word():
    prices = rows({"p": "10"}, {"p": "10 EUR"}, {"p": ""}, {"p": None}, {})
    for operation in ("sum", "average", "max"):
        assert why("summarize", {"sums": [{"operation": operation, "field": "p"}]}, prices) == \
            "“10 EUR” in the field “p” is no number."
    dates = rows({"d": "2026-01-05"}, {"d": "2026-03-05"}, {"d": ""})
    assert out("summarize", {"sums": [{"operation": "max", "field": "d"}, {"operation": "min", "field": "d"}]}, dates) == \
        [{"max_d": "2026-03-05", "min_d": "2026-01-05"}]
    for one in ("10 Kč", "1,234", "1.250.000", "2x", [1], {"a": 5}):
        assert "is no number" in why("summarize", {"sums": [{"operation": "sum", "field": "p"}]}, rows({"p": 1}, {"p": one}))
    for one, other in (("1,250", "900"), ("1.250.000", "900")):  # by their letters they are less than 900
        assert f"“{one}” in" in why("summarize", {"sums": [{"operation": "min", "field": "p"}]}, rows({"p": one}, {"p": other}))
    texts = rows({"x": True}, {"x": {"a": None}}, {"x": ["ž"]}, {"x": 1.5})
    assert out("summarize", {"sums": [{"operation": "join", "field": "x"}]}, texts) == [{"join_x": 'true, {"a": null}, ["ž"], 1.5'}]
    assert "too large" in why("summarize", {"sums": [{"operation": "sum", "field": "n"}]}, rows({"n": 10**400}, {"n": 0.5}))


@pytest.mark.parametrize(("text", "value"), [
    ("12,50", 12.5), ("1 250,50", 1250.5), ("1\u00a0250", 1250), ("-3,5", -3.5), (" 0,125 ", 0.125), ("0,5", 0.5), ("1,250", None),
    ("12 34", None), ("1,2,3", None), ("12,", None), (",5", None), ("٣,٥", None), ("10 Kč", None),
    ("1.250,50", 1250.5), ("1,250.50", 1250.5), ("-1,234,567.8", -1234567.8), ("+1.234.567,8", 1234567.8), ("1,250,000", 1250000),
    ("1.250.000", None), ("192.168.100.200", None), ("1,25.5", None), ("12,3456.7", None), ("0,125.5", None), ("1.250.50", None),
    ("1,250.500,5", None), ("1 250.50", 1250.5), ("1 250,000.5", None), ("1,250,00", None), ("1234,567.8", None), ("1,250.", None),
    (5, 5), ("1.5", 1.5), ("1.250", 1.25), ("12.50", 12.5), (True, None), (None, None)])
def test_a_number_as_people_write_it_is_one(text, value):
    """The decimals after a comma, as every Czech spreadsheet has them, after a dot elsewhere, and the other sign between the
    thousands (the owner, 26. 12. 2026). "1,250" is a thousand and a quarter to some, and one and a quarter to others; "1.250.000"
    may be a version, as "192.168.100.200" is an address: sorted among others they are texts."""
    assert values.amount(text) == value


@pytest.mark.parametrize(("column", "numbers"), [
    (["1.250", "980,00"], [1250, 980]), (["1,250", "980,00"], [1.25, 980]), (["1.250.000", "0,5"], [1250000, 0.5]),
    (["1,250", "900.00", "1,250.50"], [1250, 900, 1250.5]), (["1.250", "12.50"], [1.25, 12.5]), (["1,250", "1,250,000"], [1250, 1250000]),
    (["1,250", "1.5e3"], [1250, 1500]), (["1.250", "2.000"], [1.25, 2]), (["1,250", "2,000", "900"], [None, None, 900]),
    (["12,50", "12.50"], [12.5, 12.5]), (["12,50", "12.50", "1,250", "1.250"], [12.5, 12.5, None, None]),
    (["1,125", "1,25", "1,375", "1,5"], [1.125, 1.25, 1.375, 1.5]), (["1.250", 12.5, 980], [1.25, 12.5, 980]),
    (["2026-12-24", "10 Kč", "980,00", None, "1.250"], [None, None, 980, None, 1250]), (["-1.250", "+0,5"], [-1250, 0.5])])
def test_what_a_sign_means_is_decided_for_the_whole_column(column, numbers):
    """Value by value, "1.250" was one and a quarter beside "980,00", and a sum was wrong without a word (review of 26. 12.)."""
    read = amounts(column)
    assert [read(one) for one in column] == numbers


def test_a_column_is_summed_and_sorted_by_what_its_signs_mean():
    def summed(operation, *column, by=None):
        found = rows(*({"p": one, "g": at} for at, one in enumerate(column)))
        return [one[f"{operation}_p"] for one in out("summarize", {"group_by": by or "", "sums": [{"operation": operation, "field": "p"}]}, found)]

    def sorted_(*column):
        return [one["p"] for one in out("sort", {"order": [{"field": "p", "direction": "asc"}]}, rows(*({"p": one} for one in column)))]

    assert summed("sum", "1.250", "980,00") == [2230] and summed("max", "1.250", "980,00") == [1250]
    assert summed("sum", "1.250", "980,00", by="g") == [1250, 980]  # a group alone does not show it, the column does
    assert summed("min", "1,250", "900.00") == [900]
    assert sorted_("1,5", "1,375", "1,25", "1,125") == ["1,125", "1,25", "1,375", "1,5"]
    assert sorted_("2,000.00", "1,250.50", "1,250", "900.00") == ["900.00", "1,250", "1,250.50", "2,000.00"]
    assert sorted_("2,000", "1,250", "900") == ["900", "1,250", "2,000"]  # nothing shows it: numbers, then texts, as ever
    assert "“1,250” in the field “p” is no number." in why("summarize", {"sums": [{"operation": "sum", "field": "p"}]},
                                                          rows({"p": "1,250"}, {"p": "12,50"}, {"p": "12.50"}))


def test_two_values_compared_show_each_other_what_a_sign_means():
    def greater(left, right):
        return compare("greater", left, right)

    assert greater("1.250", "980,00") and not greater("1.250", "980.00") and greater("1,250", "900.00") and not greater("1,250", "1,5")
    assert greater("b", "a") and not greater("2026-12-24", "2026-12-25")
    for left, right in (("1,250", "900"), ("900", "1,250"), (900, "1,250")):  # by their letters 900 is more
        with pytest.raises(StepFailed) as failed:
            greater(left, right)
        assert "cannot be compared" in str(failed.value)


def test_prices_with_a_comma_are_summed_compared_and_sorted_as_numbers():
    prices = rows({"p": "9,90"}, {"p": "12,50"}, {"p": "1 000"}, {"p": 10})
    sums = [{"operation": one, "field": "p"} for one in ("sum", "min", "max")]
    assert out("summarize", {"sums": sums}, prices) == [{"sum_p": 1032.4, "min_p": 9.9, "max_p": 1000}]
    assert [one["p"] for one in out("sort", {"order": [{"field": "p", "direction": "asc"}]}, prices)] == ["9,90", 10, "12,50", "1 000"]
    # both are texts, and by their letters 9,90 was more than 10
    assert not compare("greater", "9,90", "10") and compare("less", "9,90", "12,50") and compare("equals", 12.5, "12,50")
    assert not compare("equals", "12,50", "12.5") and compare("less", "Ann", "Bob")  # two texts are one only when they are the same


@pytest.mark.parametrize("cell", ["-", "–", "N/A", "  ", "", None, True, []])
def test_a_cell_that_stands_for_no_number_is_left_out_of_a_sum(cell):
    """A daily report over a sheet failed on the first product without a price (last review of the audit)."""
    sums = [{"operation": one, "field": "p"} for one in ("sum", "average", "min", "max")]
    outcome, record = run("summarize", {"group_by": "g", "sums": sums}, rows({"p": "10"}, {"p": cell}, {"p": 5}, {"p": cell}, {"g": 1, "p": cell}))
    assert outcome.status == "success", record.error
    first, second = (one["json"] for one in record.outputs["main"])
    assert first == {"g": None, "sum_p": 15, "average_p": 7.5, "min_p": 5, "max_p": 10}
    assert (second["sum_p"], second["average_p"]) == (0, None)
    said = [(one["message"].partition(" is no number: ")[2][:15], one["values"]) for one in record.log or []]
    written = "true" if cell is True else "[]" if cell == [] else cell
    assert said == ([("it was left out", {"value": written, "field": "p"})] if str(written or "").strip() else [])


def test_duplicates_are_found_without_a_field_nobody_has_today():
    """By e-mail and phone: the first day nobody gave a phone failed (last review of the audit)."""
    people = rows({"email": "ann"}, {"email": "bob"}, {"email": "ann"})
    outcome, record = run("removeDuplicates", {"compare": "fields", "fields": "email, phone"}, people)
    assert outcome.status == "success" and [one["json"]["email"] for one in record.outputs["main"]] == ["ann", "bob"]
    assert record.log == [{"message": "No item has the field “{field}”.", "values": {"field": "phone"}}]
    assert out("removeDuplicates", {"compare": "fields", "fields": "phone"}, people[:1]) == [{"email": "ann"}]
    assert "phone" in why("removeDuplicates", {"compare": "fields", "fields": "phone, fax"}, people)


def test_every_field_to_group_by_counts():
    items = rows(*({"a": 1, "b": 1, "c": 1, "d": number} for number in (1, 2)))
    assert len(out("summarize", {"group_by": "a, b, c, d", "sums": [{"operation": "count", "field": ""}]}, items)) == 2


@pytest.mark.parametrize(("kind", "params"), [
    ("removeDuplicates", {"compare": "fields", "fields": ""}), ("aggregate", {"mode": "fields", "fields": ""}),
    ("merge", {"mode": "field", "field": ""})])
def test_fields_to_be_named_are_asked_for(kind, params):
    """Remove duplicates by no field kept one item of all."""
    assert "ame the field" in why(kind, params, rows({"n": 1}, {"n": 2}))
    flow = definition([node("m", "manualTrigger", "Start"), node("s", kind, "Step", params)], [edge("m", "s")])
    def asked_for():
        return [one.field for one in definitions.check(flow, full=True)[0] if one.node_id == "s" and one.field]

    assert asked_for() == ["field" if kind == "merge" else "fields"]
    flow["nodes"][1]["params"] = {}  # what the choice hides is not asked for
    assert asked_for() == []


# --- nothing lost on the way ------------------------------------------------------------------------------------------

def _file(files, name="file", content=b"x", as_name=None):
    return {name: files.save(io.BytesIO(content), as_name or f"{name}.txt", "text/plain").to_json()}


def test_split_out_keeps_the_files_beside_a_lone_list():
    files = MemoryFiles()
    items = [{"json": {"lines": [1, 2]}, "binary": _file(files)}]
    _outcome, record = run("splitOut", {"field": "lines"}, items, files=files)
    assert [list(one["binary"]) for one in record.outputs["main"]] == [["file"], ["file"]]
    _outcome, record = run("splitOut", {"field": "lines", "keep_other": False}, items, files=files)
    assert [one.get("binary") for one in record.outputs["main"]] == [None, None]


def test_merge_keeps_the_files_of_both():
    """Every download is called "file": of two of them one was gone."""
    from flowyard.nodes.flow import _joined

    files = MemoryFiles()
    order, invoice = _file(files, as_name="order.pdf"), _file(files, as_name="invoice.pdf")
    made = _joined({"json": {}, "binary": order}, {"json": {}, "binary": invoice}, False)
    assert {name: ref["name"] for name, ref in made["binary"].items()} == {"file": "invoice.pdf", "file_2": "order.pdf"}
    assert _joined({"json": {}, "binary": order}, {"json": {}, "binary": dict(order)}, False)["binary"] == order  # the same one


def test_two_fields_change_places():
    assert out("renameKeys", {"pairs": [{"name": "a", "value": "b"}, {"name": "b", "value": "a"}]}, rows({"a": 1, "b": 2})) == \
        [{"b": 1, "a": 2}]


def test_two_files_of_one_name_are_two_in_a_zip():
    files = MemoryFiles()
    photos = {**_file(files, "file", b"first", "image.jpg"), **_file(files, "file_2", b"second", "image.jpg")}
    _outcome, record = run("compression", {"operation": "zip"}, [{"json": {}, "binary": photos}], files=files)
    packed = record.outputs["main"][0]["binary"]["data"]
    with zipfile.ZipFile(io.BytesIO(files.files[packed["id"]])) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == {"image.jpg": b"first", "image_2.jpg": b"second"}
    _outcome, record = run("compression", {"operation": "unzip"}, [{"json": {}, "binary": {"data": packed}}], files=files)
    assert sorted(record.outputs["main"][0]["binary"]) == ["image.jpg", "image_2.jpg"]
    inside = io.BytesIO()
    with zipfile.ZipFile(inside, "w") as archive:
        archive.writestr("a/photo.jpg", b"1")
        archive.writestr("b/photo.jpg", b"2")
    kept = files.save(io.BytesIO(inside.getvalue()), "x.zip", "application/zip").to_json()
    _outcome, record = run("compression", {"operation": "unzip"}, [{"json": {}, "binary": {"data": kept}}], files=files)
    assert {key: one["name"] for key, one in record.outputs["main"][0]["binary"].items()} == {
        "photo.jpg": "photo.jpg", "photo_2.jpg": "photo_2.jpg"}  # the file's own name too: an upload uses it


def test_the_pages_of_a_loop_are_read_by_one_process(monkeypatch):
    """Each batch began one of its own: five to ten times slower than before (review of the audit's changes)."""
    begun = []

    class Counted(markup.Apart):
        def __init__(self, *given, **more):
            super().__init__(*given, **more)
            begun.append(self)

    monkeypatch.setattr(markup, "Apart", Counted)
    flow = definition([node("m", "manualTrigger", "Start"), node("l", "loop", "Loop", {"batch_size": 1}, 100),
                       node("h", "html", "Read", {"field": "page", "pairs": [{"name": "title", "value": "h1"}]}, 200),
                       node("d", "markdown", "Turn", {"mode": "to_markdown", "field": "page"}, 300)],
                      [edge("m", "l"), edge("l", "h", "batch"), edge("h", "d"), edge("d", "l") | {"input": "back"}])
    outcome = walk.run(flow, start_node_id="m", first_items=rows(*({"page": f"<h1>{number}</h1>"} for number in range(3))),
                       context=context(), on_step=lambda _record: None)
    assert [one["json"]["title"] for one in outcome.last_items] == ["0", "1", "2"]
    assert len(begun) == 1 and not begun[0].ended.alive and begun[0].process.poll() is not None


def test_a_choice_kept_as_null_is_the_first_one():
    """Made over the API or by a file; it broke the step with KeyError: None (review of the audit's changes)."""
    moved = {"operation": "add", "value": "2026-12-24T10:00:00+00:00", "amount": 1, "unit": None}
    assert out("dateTime", moved, rows({})) == out("dateTime", {**moved, "unit": "days"}, rows({}))
    _outcome, record = run("toFile", {"format": None}, rows({"a": 1}))
    assert record.status == "success" and record.outputs["main"][0]["json"]["file"] == "data.csv"


def test_a_zip_opens_a_file_as_its_turn_comes_and_dates_it_now():
    """A thousand files were all open at once: past what a server may have open, so nobody else could open one; and each
    was of 1980 (review of the audit's changes)."""
    class OneAtATime(MemoryFiles):
        opened = None

        def open(self, ref):
            assert self.opened is None or self.opened.closed
            self.opened = super().open(ref)
            return self.opened

    files = OneAtATime()
    many = {f"f{number}": _file(files, "x", b"%d" % number, f"{number}.txt")["x"] for number in range(50)}
    outcome, record = run("compression", {"operation": "zip"}, [{"json": {}, "binary": many}], files=files)
    assert outcome.status == "success", outcome.error_values
    with zipfile.ZipFile(io.BytesIO(files.files[record.outputs["main"][0]["binary"]["data"]["id"]])) as archive:
        assert archive.read("49.txt") == b"49" and len(archive.namelist()) == 50
        [compressed] = {member.compress_type for member in archive.infolist()}
        assert compressed == zipfile.ZIP_DEFLATED and abs(time.mktime((*archive.infolist()[0].date_time, 0, 0, -1)) - time.time()) < 60


def _written(kind, items, **params):
    files = MemoryFiles()
    outcome, record = run("toFile", {"format": kind, **params}, items, files=files)
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    [made] = record.outputs["main"]
    return made["binary"]["data"], files.files[made["binary"]["data"]["id"]].decode()


def _read(kind, content, **params):
    files = MemoryFiles()
    items = [{"json": {}, "binary": {"data": files.save(io.BytesIO(content), "a", "text/plain").to_json()}}]
    return out("fromFile", {"format": kind, **params}, items, files=files)


def test_a_csv_has_every_field_of_every_item():
    _ref, content = _written("csv", rows(*({"a": number} for number in range(20)), {"a": 20, "note": "lost?"}))
    assert content.splitlines()[0] == "a,note" and content.splitlines()[-1] == "20,lost?"


def test_every_column_of_a_csv_has_a_name_of_its_own():
    # the last of one name keeps it: a workflow that reads "phone" reads what it always has
    assert _read("csv", b"phone,phone,name\n111,222,Ada\n") == [{"phone_1": "111", "phone": "222", "name": "Ada"}]
    assert _read("csv", b"a,a_1,a,a\n1,2,3,4\n") == [{"a_2": "1", "a_1": "2", "a_3": "3", "a": "4"}]
    assert _read("csv", b",,a\n1,2,3\n") == [{"column1": "1", "column2": "2", "a": "3"}]
    assert _read("csv", b"a,column3\n1,2,3\n4\n") == [{"a": "1", "column3": "2", "column3_1": "3"}, {"a": "4", "column3": ""}]
    began = time.process_time()
    assert len(_read("csv", b"," * 200_000 + b"\n1\n")[0]) == 200_001 and time.process_time() - began < 5 * slower()


def test_what_one_step_writes_the_other_reads():
    items = [{"a": 1, "b": "ž, \"x\""}, {"a": 2, "b": None}]
    for kind in ("json", "json_lines", "csv"):
        ref, content = _written(kind, rows(*items))
        assert ref["name"] == {"json": "data.json", "json_lines": "data.jsonl", "csv": "data.csv"}[kind]
        back = _read(kind, content.encode())
        assert back == (items if kind != "csv" else [{"a": "1", "b": "ž, \"x\""}, {"a": "2", "b": ""}])
    assert _written("text", rows({"t": "a"}, {"t": None}, {}, {"t": True}, {"t": 2}), field="t")[1] == "a\ntrue\n2"
    markdown = "| a | b |\n| --- | --- |\n| 1 | 2 |"
    [html] = out("markdown", {"mode": "to_html"}, rows({"data": markdown}))
    assert "<table>" in html["data"] and out("markdown", {"mode": "to_markdown"}, rows(html)) == [{"data": markdown}]
    mime_lines = base64.encodebytes(b"x" * 100).decode()
    assert out("crypto", {"operation": "base64_decode", "value": mime_lines, "into": "v"}) == [{"v": "x" * 100}]


@pytest.mark.parametrize(("params", "content", "said"), [
    ({"format": "csv", "delimiter": '"'}, b"a", "A separator is one character"), ({"format": "csv", "delimiter": "\n"}, b"a", "A separator"),
    ({"format": "json"}, b"[" * 100_000, "The file is no JSON"), ({"format": "json_lines"}, b'{"a": 1}\n{oops}\n', "no JSON: 2: "),
    ({"format": "json"}, b"", "The file is no JSON"), ({"format": "json"}, b" \n", "The file is no JSON")])
def test_ordinary_mistakes_are_said_in_words(params, content, said):
    files = MemoryFiles()
    items = [{"json": {}, "binary": {"data": files.save(io.BytesIO(content), "a", "text/plain").to_json()}}]
    assert said in why("fromFile", params, items, files=files)


# --- dates ------------------------------------------------------------------------------------------------------------

def moment(operation, value="", **params):
    return out("dateTime", {"operation": operation, "value": value, "zone": "UTC", **params})[0]["date"]


def test_now_is_iso_text_where_json_wants_a_value():
    """{"at": "{{ now }}"} failed the call, and Respond to webhook with a statement of SQL."""
    kept = []
    run("respondToWebhook", {"body": "json", "json": {"at": "{{ now }}", "day": "{{ now.date() }}"}}, respond=kept.append)
    assert json.dumps(kept[0]["body"]) == '{"at": "2026-11-28T12:00:00+00:00", "day": "2026-11-28"}'
    assert out("if", {"conditions": [{"left": "{{ now }}", "operator": "greater", "right": "2026-01-01"}]}, output="true") == [{}]


def test_a_date_is_written_in_its_pattern():
    pattern = {"pattern": "DD.MM.YYYY HHmm"}
    assert moment("now", **pattern) == "28.11.2026 1200" and moment("format", "2026-12-24", **pattern) == "24.12.2026 0000"
    assert moment("add", "2026-12-24", amount=1, unit="days", **pattern) == "25.12.2026 0000"
    assert moment("parse", "24.12.2026 0815", **pattern) == "2026-12-24T08:15:00+00:00"
    assert moment("format", "2026-12-24T08:15:00", pattern="DDMMmm%") == "241215%"
    assert moment("add", moment("format", "2026-12-24", pattern="YYYYMMDD"), amount=1, unit="days") == "2026-12-25T00:00:00+00:00"
    assert moment("format", "86400") == "1970-01-02T00:00:00+00:00" and moment("format", "12345678") == "1970-05-23T21:21:18+00:00"


@pytest.mark.parametrize(("first", "second", "unit", "found"), [
    ("2026-01-01", "2026-02-01", "months", 1), ("2025-01-01", "2026-01-01", "years", 1), ("2008-12-25", "2026-12-25", "years", 18),
    ("2026-01-31", "2026-02-28", "months", 1), ("2026-03-31", "2026-02-28", "months", -1), ("2026-02-01", "2026-01-01", "months", -1),
    ("2026-02-01", "2026-02-15", "months", 0.5), ("2026-01-01", "2026-07-01", "years", 0.5), ("2026-01-01", "2026-01-01", "months", 0)])
def test_months_and_years_are_those_of_the_calendar(first, second, unit, found):
    """From 1 January 2025 to 1 January 2026 was 0.9993 years."""
    assert moment("difference", first, second=second, unit=unit) == found


def test_half_a_year_is_six_months_and_half_a_month_none():
    assert moment("add", "2026-01-01", amount=0.5, unit="years") == "2026-07-01T00:00:00+00:00"
    assert "Only whole months" in why("dateTime", {"operation": "add", "value": "2026-01-01", "amount": 1.5, "unit": "months"})


def test_a_text_of_one_expression_is_written_as_json():
    kept = []
    run("respondToWebhook", {"body": "text", "text": "{{ json }}"}, rows({"paid": True, "note": None}), respond=kept.append)
    run("formEnding", {"title": "{{ json.paid }}", "text": "{{ json }}"}, rows({"paid": True}), respond=kept.append, form_run=True)
    assert kept[0]["body"] == '{"paid": true, "note": null}'
    assert (kept[1]["form"]["title"], kept[1]["form"]["text"]) == ("true", '{"paid": true}')
    assert why("stopAndError", {"message": "{{ json.paid }}"}, rows({"paid": False})) == "Stopped with the error: false"


# --- XML and HTML -----------------------------------------------------------------------------------------------------

def xml(mode, value):
    return out("xml", {"mode": mode}, rows({"data": value}))[0]["data"]


def test_xml_loses_no_text_and_takes_the_names_xml_has():
    assert xml("to_json", "<p>Hello <b>big</b> world</p>") == {"p": {"b": "big", "#text": "Hello world"}}
    assert xml("to_xml", {"items": [1, 2]}) == "<root><items>1</items><items>2</items></root>"
    assert xml("to_xml", {"částka": 5}) == "<částka>5</částka>" and xml("to_json", "<částka>5</částka>") == {"částka": "5"}
    assert xml("to_xml", {"a": "x\x0by"}) == "<a>xy</a>"
    soap = {"soap:Envelope": {"@xmlns:soap": "http://schemas.xmlsoap.org/soap/envelope/", "soap:Body": "x"}}
    assert xml("to_json", xml("to_xml", soap)) == {"{http://schemas.xmlsoap.org/soap/envelope/}Envelope": {
        "{http://schemas.xmlsoap.org/soap/envelope/}Body": "x"}}
    feed = xml("to_json", '<feed xmlns="http://www.w3.org/2005/Atom" lang="cs"><id>1</id></feed>')
    assert xml("to_json", xml("to_xml", feed)) == feed
    for name in ("a b", "a><b", "1a", "", "a/", "²"):
        assert "is no XML name" in why("xml", {"mode": "to_xml"}, rows({"data": {name: "x", "ok": 1}}))


def test_a_long_list_in_xml_takes_time_with_its_length():
    """100 000 entries took six seconds, 2 MB of them five minutes in which nobody was served."""
    began = time.process_time()
    [made] = out("xml", {}, rows({"data": "<a>" + "<b/>" * 300_000 + "</a>"}))
    assert len(made["data"]["a"]["b"]) == 300_000 and time.process_time() - began < 12 * slower()


def html(page, selector, **params):
    return out("html", {"pairs": [{"name": "x", "value": selector}], **params}, rows({"data": page}))[0]["x"]


def test_a_text_of_html_has_spaces_where_a_page_has_them():
    assert html("<p>10<span>,50</span> Kč</p>", "p") == "10,50 Kč" and html("H<sub>2</sub>O<p>x</p>", "p") == "x"
    assert html("<tr><td>1</td><td>2</td></tr>", "tr") == "1 2" and html("<div>a<br>b<div>c</div>d</div>", "div") == "a b c d"
    assert html("<div>a<script>var x</script>b</div>", "div") == "ab" and html('<script>{"a": 1}</script>', "script") == '{"a": 1}'
    assert html("<a href=x>1</a><a>2</a>", "a", **{"return": "attribute", "attribute": "href", "all": True}) == ["x", None]
    assert "is not valid" in why("html", {"pairs": [{"name": "x", "value": "p["}]}, rows({"data": "<p>"}))


# --- what a stranger sends --------------------------------------------------------------------------------------------

def _zip(method, size, says=None):
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", method) as archive:
        archive.writestr("a.bin", b"\0" * size)
    content = raw.getvalue()
    if says is not None:  # what the archive says of the size: in the local head and in the list
        for at in (22, content.index(b"PK\x01\x02") + 24):
            content = content[:at] + says.to_bytes(4, "little") + content[at + 4:]
    return content


def unzip(content, files=None):
    files = files or MemoryFiles()
    items = [{"json": {}, "binary": {"data": files.save(io.BytesIO(content), "a.zip", "application/zip").to_json()}}]
    return why("compression", {"operation": "unzip"}, items, files=files)


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_an_archive_that_unpacks_without_a_bound_is_not_unpacked(method):
    """1.6 KB took two gigabytes."""
    content, before = _zip(method, 300_000_000, says=10), peak()
    assert "compression method" in unzip(content) and peak() - before < 100


def test_a_zip_bomb_stops_at_its_limit():
    content, before = _zip(zipfile.ZIP_DEFLATED, 150_000_000, says=10), peak()
    assert "could not be unpacked" in unzip(content) or "larger than 100 MB" in unzip(content)
    assert "larger than 100 MB" in unzip(_zip(zipfile.ZIP_DEFLATED, 150_000_000)) and peak() - before < 250


def test_a_broken_archive_says_so():
    assert "is no zip archive" in unzip(b"nothing like it")
    version = bytearray(_zip(zipfile.ZIP_DEFLATED, 10))
    version[version.index(b"PK\x01\x02") + 6] = 99
    assert "zip file version 9.9" in unzip(bytes(version))
    files = MemoryFiles()
    items = [{"json": {}, "binary": {"data": files.save(io.BytesIO(gzip.compress(b"abc")[:-6]), "a.gz", "x").to_json()}}]
    assert "is no gzip archive" in why("compression", {"operation": "gunzip"}, items, files=files)


def test_much_made_of_little_stops_as_it_is_made():
    """A CSV of 170 KB and a webhook's body of 300 KB each filled the server's memory."""
    wide = (",".join(f"c{number}" for number in range(8000)) + "\n" + "1\n" * 8000).encode()
    files, before = MemoryFiles(), peak()
    items = [{"json": {}, "binary": {"data": files.save(io.BytesIO(wide), "a", "text/plain").to_json()}}]
    outcome, _record = run("fromFile", {"format": "csv"}, items, files=files)
    assert outcome.error_message == walk.TOO_MUCH_DATA
    body = {"lines": [0] * 20_000, **{f"a{number}": 0 for number in range(8000)}}
    for settings in ({}, {"on_error": "continue"}, {"retry": {"max": 3}}):
        outcome, _record = run("splitOut", {"field": "lines"}, rows(body), settings=settings)
        assert outcome.error_message == walk.TOO_MUCH_DATA
    assert peak() - before < 900


def test_a_step_tried_again_counts_what_it_gives_once(monkeypatch):
    monkeypatch.setattr(walk, "MAX_ITEMS", 5)
    tries = []

    def given(_ctx, _index, _item):
        tries.append(1)

        def items():
            yield from rows({"n": 1}, {"n": 2}, {"n": 3})
            if len(tries) < 3:
                raise ValueError("not yet")
        return {"main": items()}

    monkeypatch.setattr(REGISTRY["set"], "run_item", staticmethod(given))
    outcome, record = run("set", {}, settings={"retry": {"max": 3}})
    assert outcome.status == "success" and len(record.outputs["main"]) == 3


def test_a_page_of_a_stranger_is_read_apart():
    """120 KB of nested HTML took a minute and a gigabyte of the server; nothing ended it."""
    nested = "<div>" * 20_000 + "x"
    began, before = time.monotonic(), peak()
    outcome, _record = run("html", {"pairs": [{"name": "x", "value": "div"}], "all": True, "return": "html"},
                           rows({"data": nested}), cancelled=lambda: time.monotonic() - began > 1.5)
    assert outcome.status in ("canceled", "error") and time.monotonic() - began < 8 * slower() and peak() - before < 100
    items = "<ol>" + "<li>a</li>" * 30_000 + "</ol>"
    [made] = out("markdown", {"mode": "to_markdown"}, rows({"data": items}))
    assert made["data"].endswith("30000. a") and time.monotonic() - began < 30 * slower()
    assert "nested too deep" in why("markdown", {"mode": "to_markdown"}, rows({"data": "<blockquote>" * 2000}))


# --- the Code step ----------------------------------------------------------------------------------------------------

def test_the_steps_before_go_to_code_only_when_it_asks_for_them(monkeypatch):
    """With 20 MB of data in the steps before, `return items` over one item failed: "The code failed: null"."""
    seen = []
    real = code._setup
    monkeypatch.setattr(code, "_setup", lambda *args, **more: seen.append(real(*args, **more)) or seen[-1])
    flow = definition([node("m", "manualTrigger", "Start"), node("a", "set", "Before", {"fields": [{"name": "x", "value": "1"}]}, 100),
                       node("c", "code", "Code", {"code": "return items;"}, 200),
                       node("d", "code", "Asks", {"code": 'return [{x: steps["Before"][0].x}];'}, 300)],
                      [edge("m", "a"), edge("a", "c"), edge("c", "d")])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=lambda _record: None)
    assert outcome.last_items == [{"json": {"x": "1"}}]
    assert [json.loads(one["steps"]).get("Before") for one in seen] == [None, [{"x": "1"}]]


def test_many_items_go_through_code():
    items = [{"json": {"id": number, "name": f"Customer number {number}", "mail": f"{number}@example.com", "ok": True}}
             for number in range(100_000)]
    assert len(out("code", {"code": "return items.map(one => ({...one, seen: 1}));"}, items)) == 100_000


def test_a_long_whole_number_stays_the_number_it_is():
    given = {"id": 1145141919810893001, "low": -9007199254740993, "exact": 9007199254740991, "text": "1145141919810893001 \" 12345678901234567",
             "float": 0.12345678901234568, "big": 1e300}
    [made] = out("code", {"code": "return items;"}, rows(given))
    assert made == {**given, "id": "1145141919810893001", "low": "-9007199254740993"}


@pytest.mark.parametrize(("written", "message"), [
    ("return [{a: 10n}]", code.FAILED_SOMEWHERE), ("const a = {}; a.a = a;\nreturn [a]", code.FAILED_SOMEWHERE),
    ("const a = 1;\nnull.x;", code.FAILED)])
def test_code_names_only_lines_it_has(written, message):
    outcome, record = run("code", {"code": written})
    assert record.error["message"] == message and record.error["values"].get("line", 2) == 2


def test_code_that_ends_too_early_says_so(monkeypatch):
    code.CHECKED.clear()
    assert code.problems({"code": "const a = 1;\nreturn ("}) == [("code", code.UNFINISHED, {"line": 2, "column": 9})]
    monkeypatch.setattr(code, "CHECK_SECONDS", 0.001)
    monkeypatch.setattr(code, "UNTOLD_SECONDS", 0)
    assert code.syntax("return )", "all") is None
    monkeypatch.undo()
    assert code.syntax("return )", "all")[:2] == (1, 8)  # not remembered as code that compiles


def test_a_step_leaves_no_process_behind(monkeypatch):
    real, started = subprocess.Popen, []
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **more: started.append(real(*args, **more)) or started[-1])
    gc.disable()  # it was left to the collector, which a quiet server does not run for long
    try:
        run("code", {"code": "return 5;", "mode": "each"})
        run("html", {"pairs": [{"name": "x", "value": "p["}]}, rows({"data": "<p>"}))
        assert started and all(process.poll() is not None for process in started)
    finally:
        gc.enable()


def test_code_runs_beside_many_open_files():
    """A stranger's 1100 idle connections broke every Code step."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if hard < 2000:
        pytest.skip("this system gives a process fewer files")
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 2000), hard))
    held = [open(os.devnull, "rb") for _ in range(1100)]
    try:
        assert out("code", {"code": "return items;"}) == [{}]
    finally:
        for one in held:
            one.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


# --- what the window shows --------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("kind", "values", "shown"), [
    ("dateTime", {"operation": "now"}, {"operation", "pattern", "zone", "into"}),
    ("dateTime", {"operation": "difference"}, {"operation", "value", "second", "unit", "zone", "into"}),
    ("crypto", {"operation": "uuid"}, {"operation", "into"}), ("crypto", {"operation": "random"}, {"operation", "length", "into"}),
    ("crypto", {"operation": "hmac"}, {"operation", "value", "algorithm", "secret", "encoding", "into"}),
    ("compression", {"operation": "gzip"}, {"operation", "files"}),
    ("compression", {"operation": "zip"}, {"operation", "files", "file_name", "into"}),
    ("ftp", {"operation": "list"}, {"operation", "path"}), ("smb", {"operation": "rename"}, {"operation", "path", "new_path"}),
    ("ftp", {"operation": "upload"}, {"operation", "path", "file"}), ("smb", {"operation": "download"}, {"operation", "path", "into"}),
    ("aggregate", {"mode": "items"}, {"mode", "name"}), ("removeDuplicates", {"compare": "all"}, {"compare"})])
def test_a_window_shows_what_its_operation_reads(kind, values, shown):
    step = REGISTRY[kind]
    merged = step.merged_params(values)
    assert {param["name"] for param in step.params
            if definitions._shown(step, merged, param.get("shown_when") or {})} == shown


def test_a_text_is_not_cut_before_its_secrets_are_hidden():
    """A cut in a step left the start of a token the run would have masked."""
    token = "tok-" + "x" * 2000
    outcome, record = run("stopAndError", {"message": "a" * 480 + token})
    assert record.error["values"]["text"].endswith(token) and outcome.status == "error"
    _outcome, record = run("code", {"code": f"console.log('{'a' * 990 + token}'); return [];"})
    assert record.log == ["a" * 990 + token]


def test_a_text_of_many_digits_is_no_number_at_once():
    """A pattern that read "111…1x" in as many ways as it has digits held the whole server: a hundred thousand digits in a
    webhook's field, and an IF that looked at it, were minutes for everybody (found by .superpowers/tools/redos.py)."""
    from flowyard.nodes import values

    started = time.monotonic()
    for given in ("1" * 200_000 + "x", "." + "1" * 200_000 + "x", "1" * 100_000 + "." + "1" * 100_000 + "e", "+" * 200_000):
        assert values.number(given) is None
    assert [values.number(given) for given in ("1.", ".5", "-1.5e3", "1e5", "+7", "1.2.3", ".", "e5", "1e")] == \
        [1.0, 0.5, -1500.0, 100000.0, 7, None, None, None, None]
    assert time.monotonic() - started < 2 * slower()
