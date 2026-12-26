# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project variables (plan 36, Task 5; spec 2026-12-04 chat starts and variables, B; the owner, 4. 12.): members read
them, editors and owners change any, the person who made one changes their own; a value of its type; a production
value and for UAT the same or its own; each change audited."""
from __future__ import annotations

import json

import pytest

from flowyard import variables
from flowyard.models import Workflow
from flowyard.projects import Invalid, NotFound
from flowyard.roles import Forbidden
from tests._world import add_user, build, events_after, last_event, set_role


@pytest.fixture
def world(database):
    people, ids = build(database)
    with database.session() as db:
        people["rita"] = add_user(db, "Rita", "member")
    set_role(database, ids["finance"], people["otto"], "editor")
    set_role(database, ids["finance"], people["rita"], "runner")
    return database, people, ids


def _make(database, person, project_id, name="limit", type_="number", production="100", **more):
    with database.session() as db:
        return variables.create(db, db.merge(person), project_id, name=name, type=type_, production=production,
                                uat=more.get("uat"), uat_same=more.get("uat_same", True),
                                comment=more.get("comment", "The most one invoice may be")).id


def test_a_member_reads_and_an_editor_changes(world):
    database, people, ids = world
    made = _make(database, people["otto"], ids["finance"])
    with database.session() as db:
        (row,) = variables.list(db, db.merge(people["rita"]), ids["finance"])
        assert (row.name, row.type, row.production, row.comment) == ("limit", "number", 100,
                                                                     "The most one invoice may be")
        assert row.created_by_name == "Otto"
    with database.session() as db:
        variables.update(db, db.merge(people["mia"]), made, production="250")  # an owner
    with database.session() as db:
        with pytest.raises(Forbidden):
            variables.create(db, db.merge(people["rita"]), ids["finance"], name="other", type="text",
                             production="x", uat=None, uat_same=True, comment="")
        with pytest.raises(NotFound):  # not a member
            variables.list(db, db.merge(add_user(db, "Stranger", "member")), ids["finance"])


def test_who_may_change_a_variable(world):
    database, people, ids = world
    made = _make(database, people["otto"], ids["finance"])
    set_role(database, ids["finance"], people["otto"], "runner")  # its maker, now a runner
    with database.session() as db:
        variables.update(db, db.merge(people["otto"]), made, comment="Raised by Otto")
    with database.session() as db, pytest.raises(Forbidden):
        variables.update(db, db.merge(people["rita"]), made, production="1")
    with database.session() as db, pytest.raises(Forbidden):
        variables.delete(db, db.merge(people["rita"]), made)
    with database.session() as db:
        assert [one.may_change for one in variables.list(db, db.merge(people["otto"]), ids["finance"])] == [True]
        assert [one.may_change for one in variables.list(db, db.merge(people["rita"]), ids["finance"])] == [False]
        variables.delete(db, db.merge(people["otto"]), made)


@pytest.mark.parametrize(("type_", "typed", "stored"), [("number", "12.5", 12.5), ("number", "7", 7),
                                                        ("boolean", "true", True), ("boolean", "no", False),
                                                        ("json", '{"a": [1]}', {"a": [1]}), ("text", " x ", " x ")])
def test_values_are_checked_by_type(world, type_, typed, stored):
    database, people, ids = world
    made = _make(database, people["otto"], ids["finance"], type_=type_, production=typed)
    with database.session() as db:
        assert variables.get(db, made).production == stored


@pytest.mark.parametrize(("type_", "typed"), [("number", "ten"), ("boolean", "maybe"), ("json", "{oops")])
def test_a_value_not_of_its_type_is_refused(world, type_, typed):
    database, people, ids = world
    with pytest.raises(Invalid) as refused:
        _make(database, people["otto"], ids["finance"], type_=type_, production=typed)
    assert refused.value.problems[0].field == "production"


def test_uat_the_same_or_its_own(world):
    database, people, ids = world
    same = _make(database, people["otto"], ids["finance"], name="same")
    own = _make(database, people["otto"], ids["finance"], name="own", uat="5", uat_same=False)
    with database.session() as db:
        assert variables.value_of(variables.get(db, same), "uat") == 100
        assert variables.value_of(variables.get(db, own), "uat") == 5
        assert variables.value_of(variables.get(db, own), "production") == 100
        assert variables.read(db, ids["finance"], ["own", "missing"], "uat") == {"own": 5}
        assert variables.read(db, ids["finance"], [], "production") == {"own": 100, "same": 100}


def test_each_change_is_audited(world):
    database, people, ids = world
    before = last_event(database)
    made = _make(database, people["otto"], ids["finance"])
    with database.session() as db:
        variables.update(db, db.merge(people["mia"]), made, production="5")
        variables.delete(db, db.merge(people["mia"]), made)
    assert [event[0] for event in events_after(database, before)] == ["variable.created", "variable.changed",
                                                                      "variable.deleted"]


@pytest.mark.parametrize("name", ["limit", "LIMIT", "2fast", "with space", "x" * 65])
def test_a_name_is_unique_in_its_project_and_of_its_shape(world, name):
    database, people, ids = world
    _make(database, people["otto"], ids["finance"])
    with pytest.raises(Invalid) as refused:
        _make(database, people["otto"], ids["finance"], name=name)
    assert refused.value.problems[0].field == "name"


def test_a_comment_has_at_most_500_characters(world):
    database, people, ids = world
    with pytest.raises(Invalid):
        _make(database, people["otto"], ids["finance"], comment="x" * 501)


def test_a_variable_a_uat_step_made_saves_without_a_production_value(world):
    """Review of plans 34-36, I6: its production value is none, and the form would not save without one."""
    database, people, ids = world
    with database.session() as db:
        variables.write(db, db.get(Workflow, ids["Invoices"]), "seen", "3", "number", "uat", author_id=None)
    with database.session() as db:
        (made,) = [one for one in variables.list(db, db.merge(people["mia"]), ids["finance"]) if one.name == "seen"]
        variables.update(db, db.merge(people["mia"]), made.id, production="", uat="3", uat_same=False, comment="Mine")
    with database.session() as db:
        saved = variables.get(db, made.id)
        assert (saved.production, saved.uat, saved.comment) == (None, 3, "Mine")


@pytest.mark.parametrize(("type_", "typed", "value"), [
    ("json", '"123"', "123"), ("json", '"true"', "true"), ("json", '"abc"', "abc"), ("json", '""', ""), ("json", "null", None),
    ("json", '{"a": [1, true]}', {"a": [1, True]}), ("text", "a\nb", "a\nb"), ("number", "2.5", 2.5), ("boolean", "yes", True)])
def test_a_mended_comment_leaves_the_value_as_it_is(world, type_, typed, value):
    """A JSON text went through JSON's reader again: "123" became a number, and "abc" could not be saved."""
    database, people, ids = world
    made = _make(database, people["otto"], ids["finance"], type_=type_, production=typed)
    with database.session() as db:
        row, otto = variables.get(db, made), db.merge(people["otto"])
        form = {field: variables.as_text(row.type, getattr(row, field)) for field in ("production", "uat")}
        sent = {field: text.replace("\n", "\r\n") for field, text in form.items()}  # as a browser sends it
        assert variables.update(db, otto, made, **sent, type=type_, comment="What it is for", shown=form)
    with database.session() as db:
        row = variables.get(db, made)
        assert (row.production, type(row.production), row.comment) == (value, type(value), "What it is for")


@pytest.mark.parametrize(("type_", "before", "after", "stored"), [
    ("json", '{"on": 1}', '{"on": true}', {"on": True}), ("json", "0", "false", False), ("json", "[1]", "[1.0]", [1.0])])
def test_one_changed_to_true_is_a_change(world, type_, before, after, stored):
    """To Python 1 is True: "Nothing changed." on the page, and a step's write was lost without a word."""
    database, people, ids = world
    made = _make(database, people["otto"], ids["finance"], type_=type_, production=before)
    with database.session() as db:
        assert variables.update(db, db.merge(people["otto"]), made, production=after)
    with database.session() as db:
        assert repr(variables.get(db, made).production) == repr(stored)
        variables.write(db, db.get(Workflow, ids["Invoices"]), "limit", before, type_, "production", author_id=None)
    with database.session() as db:
        assert repr(variables.get(db, made).production) == repr(json.loads(before))


def test_a_uat_value_of_its_own_left_empty(world):
    """The empty text is a value; of any other type nothing typed is none."""
    database, people, ids = world
    for type_, typed, value in (("text", "x", ""), ("number", "5", None)):
        made = _make(database, people["otto"], ids["finance"], name=type_, type_=type_, production=typed)
        with database.session() as db:
            variables.update(db, db.merge(people["otto"]), made, production=typed, uat="", uat_same=False,
                             shown={"production": typed, "uat": ""})
        with database.session() as db:
            assert variables.value_of(variables.get(db, made), "uat") == value


def test_a_big_whole_number_keeps_its_digits():
    """Review of plans 34-36, minor: numbers went through float (a Discord snowflake lost its last digits)."""
    assert variables.parse("number", "1045678901234567891", "value") == 1045678901234567891
    assert variables.parse("number", "2.50", "value") == 2.5
