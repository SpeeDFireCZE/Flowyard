# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 89, task 3: n8n's PostgreSQL and MySQL as Flowyard's query with parameters: a query of its own, and the statement
that its other operations stand for; those run against the test server too."""
from __future__ import annotations

import secrets
import time

import pytest

from tests._speed import slower
from tests.conftest import needs_pg, pg_password
from tests.test_foreign_steps import one
from tests.test_sql_steps import PG, run


def _where(*rows):
    return {"values": [dict(zip(("column", "condition", "value"), row, strict=False)) for row in rows]}


def _named(name):
    return {"__rl": True, "mode": "list", "value": name}


def _rows(*values):
    return [{"value": value} for value in values]


@pytest.mark.parametrize(("given", "query", "parameters"), [
    ({"query": "SELECT 1"}, "SELECT 1", []),
    ({"query": "=SELECT * FROM a WHERE id = {{ $json.id * 2 }} AND name LIKE 'x%'"}, "SELECT * FROM a WHERE id = {{ (json.id|number * 2)|number }} AND name LIKE 'x%%'", []),
    ({"query": "SELECT $2, $1, $2", "options": {"queryReplacement": "={{ $json.a }}, two"}}, "SELECT %s, %s, %s", _rows("two", "{{ json.a }}", "two")),
    ({"query": "SELECT $1", "options": {"queryReplacement": "={{ $json.a }}"}}, "SELECT %s", _rows("{{ json.a }}")),
    ({"query": "SELECT $1", "options": {"queryReplacement": "={{ [$json.a, 'b, c'][0] }}"}}, "SELECT %s", _rows('{{ [json.a, "b, c"][0] }}'))])
def test_a_query_and_its_parameters(given, query, parameters):
    for kind, step in (("postgres", "postgres"), ("mySql", "mysql")):
        made, notes, said = one(kind, {"operation": "executeQuery", **given}, 2.5, reads="={{ $json.name }}")
        assert made == (step, {"query": query, **({"parameters": parameters} if parameters else {})}) and not notes and said == "{{ json.name }}"


def test_a_list_for_all_the_parameters_and_what_cannot_be_a_parameter():
    made, _notes, _said = one("postgres", {"operation": "executeQuery", "query": "SELECT $1, $2", "options": {"queryReplacement": "={{ $json.all }}"}}, 2.5)
    assert made[1] == {"query": "SELECT %s, %s", "parameters_list": "{{ json.all }}"}
    made, notes, _said = one("postgres", {"operation": "executeQuery", "query": "SELECT $1:csv FROM a", "options": {"queryReplacement": "a"}}, 2.5)
    assert made[1] == {"query": "SELECT $1:csv FROM a"} and "$1:csv" in notes
    made, notes, _said = one("postgres", {"operation": "executeQuery", "query": "SELECT $3", "options": {"queryReplacement": "a"}}, 2.5)
    assert made[1]["parameters"] == _rows("") and "$3" in notes
    made, _notes, _said = one("postgres", {"operation": "executeQuery", "query": "SELECT $1", "additionalFields": {"queryParams": "a,b.c"}}, 1)
    assert made[1] == {"query": "SELECT %s", "parameters": _rows("{{ json.a }}")}  # the first version named fields


def test_a_long_list_of_parameters_takes_no_time():
    """Each element was copied for each of its letters: one of 1.9 MB took more than a minute."""
    def made(given):
        return one("postgres", {"operation": "executeQuery", "query": "SELECT $1, $2", "options": {"queryReplacement": f"={{{{ {given} }}}}"}}, 2.5)[0][1]

    began = time.monotonic()
    assert made(f"[{'a' * 1_900_000}, 1]")["code"].startswith("throw")  # no step takes a text so long
    assert time.monotonic() - began < 4 * slower()
    assert made("[f($json.a, 1), 'b, ]c']")["parameters"] == [{"value": "{{ f(json.a, 1) }}"}, {"value": "{{ 'b, ]c' }}"}]


def test_a_query_reads_the_data_where_they_are():
    made, _notes, _said = one("postgres", {"operation": "executeQuery", "query": "=SELECT {{ $json.a }}, $1", "options": {"queryReplacement": "={{ $json.b }}"}},
                              2.5, after_chat=True)
    assert made[1] == {"query": 'SELECT {{ json.telegram.a|text|replace("%", "%%") }}, %s', "parameters": _rows("{{ json.telegram.b }}")}


@pytest.mark.parametrize(("name", "query"), [
    ("50 % off", "SELECT '50 %% off' AS a, 3 AS b"), (None, "SELECT '' AS a, 3 AS b"), (5, "SELECT '5' AS a, 3 AS b")])
def test_a_percent_sign_an_item_brings_into_a_query(name, query):
    """It ended the run: a % is doubled in every query here."""
    from flowyard.engine.expressions import default_engine

    made, _notes, _said = one("postgres", {"operation": "executeQuery", "query": "SELECT '{{ $json.name }}' AS a, {{ $json.list.length }} AS b"}, 2.5)
    assert default_engine.evaluate(made[1]["query"], {"json": {"name": name, "list": [1, 2, 3]}}) == query


ORDERS = {"schema": _named("public"), "table": _named('odd "orders" 100%')}


@pytest.mark.parametrize(("given", "query", "parameters"), [
    ({"operation": "select", "options": {}}, 'SELECT * FROM {t} LIMIT 50', []),
    ({"operation": "select", "returnAll": True, "where": _where(("id", "equal", "={{ $json.id }}"), ("note", "IS NULL")), "combineConditions": "OR",
      "sort": {"values": [{"column": "id", "direction": "DESC"}, {"column": "name"}]}, "options": {"outputColumns": ["id", "name"]}},
     'SELECT "id", "name" FROM {t} WHERE "id" = %s OR "note" IS NULL ORDER BY "id" DESC, "name" ASC', _rows("{{ json.id }}")),
    ({"columns": {"mappingMode": "defineBelow", "value": {"name": "={{ $json.name }}", "count": 5, "paid": True, "note": None}, "matchingColumns": []}},
     'INSERT INTO {t} ("name", "count", "paid", "note") VALUES (%s, %s, %s, %s) RETURNING *', _rows("{{ json.name }}", "{{ 5 }}", "{{ true }}", "{{ none }}")),
    ({"operation": "insert", "dataMode": "defineBelow", "valuesToSend": {"values": [{"column": "a", "value": "b"}]}, "options": {"skipOnConflict": True}},
     'INSERT INTO {t} ("a") VALUES (%s) ON CONFLICT DO NOTHING RETURNING *', _rows("b")),
    ({"operation": "update", "columns": {"mappingMode": "defineBelow", "value": {"id": "={{ $json.id }}", "name": "x"}, "matchingColumns": ["id"]}},
     'UPDATE {t} SET "name" = %s WHERE "id" = %s RETURNING *', _rows("x", "{{ json.id }}")),
    ({"operation": "update", "dataMode": "defineBelow", "columnToMatchOn": "id", "valueToMatchOn": "7", "valuesToSend": {"values": [{"column": "name", "value": "x"}]}},
     'UPDATE {t} SET "name" = %s WHERE "id" = %s RETURNING *', _rows("x", "7")),
    ({"operation": "upsert", "columns": {"mappingMode": "defineBelow", "value": {"id": "1", "name": "x"}, "matchingColumns": ["id"]}},
     'INSERT INTO {t} ("id", "name") VALUES (%s, %s) ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name" RETURNING *', _rows("1", "x")),
    ({"operation": "upsert", "dataMode": "defineBelow", "columnToMatchOn": "id", "valueToMatchOn": "7", "valuesToSend": {"values": [{"column": "name", "value": "x"}]}},
     'INSERT INTO {t} ("name", "id") VALUES (%s, %s) ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name" RETURNING *', _rows("x", "7")),
    ({"operation": "deleteTable", "deleteCommand": "delete", "where": _where(("id", ">=", "3"))}, 'DELETE FROM {t} WHERE "id" >= %s', _rows("3")),
    ({"operation": "deleteTable", "restartSequences": True, "options": {"cascade": True}}, "TRUNCATE TABLE {t} RESTART IDENTITY CASCADE", []),
    ({"operation": "deleteTable", "deleteCommand": "drop"}, "DROP TABLE {t}", [])])
def test_what_the_other_operations_stand_for(given, query, parameters):
    made, notes, _said = one("postgres", {**ORDERS, **given}, 2.5)
    query = query.replace("{t}", '"public"."odd ""orders"" 100%%"')
    assert made == ("postgres", {"query": query, **({"parameters": parameters} if parameters else {})}) and not notes


def test_mysql_has_its_own_words():
    table = {"table": _named("odd `orders`")}
    values = {"mappingMode": "defineBelow", "value": {"id": "1", "name": "x"}, "matchingColumns": ["id"]}
    for given, query in (({"operation": "select"}, "SELECT * FROM `odd ``orders``` LIMIT 50"),
                         ({"operation": "insert", "columns": values}, "INSERT INTO `odd ``orders``` (`id`, `name`) VALUES (%s, %s)"),
                         ({"operation": "insert", "columns": values, "options": {"skipOnConflict": True}}, "INSERT IGNORE INTO `odd ``orders``` (`id`, `name`) VALUES (%s, %s)"),
                         ({"operation": "upsert", "columns": values}, "INSERT INTO `odd ``orders``` (`id`, `name`) VALUES (%s, %s) ON DUPLICATE KEY UPDATE `name` = VALUES(`name`)"),
                         ({"operation": "update", "columns": values}, "UPDATE `odd ``orders``` SET `name` = %s WHERE `id` = %s"),
                         ({"operation": "deleteTable"}, "TRUNCATE TABLE `odd ``orders```")):
        assert one("mySql", {**table, **given}, 2.4)[0][1]["query"] == query


@pytest.mark.parametrize("given", [
    {"operation": "insert", "columns": {"mappingMode": "autoMapInputData"}}, {"operation": "insert"}, {"operation": "insert", "dataMode": "autoMapInputData"},
    {"operation": "update", "columns": {"mappingMode": "defineBelow", "value": {"id": "1"}, "matchingColumns": ["id"]}},
    {"operation": "update", "columns": {"mappingMode": "defineBelow", "value": {"name": "x"}, "matchingColumns": []}},
    {"operation": "deleteTable", "deleteCommand": "delete"},  # with no condition: every row, and nobody said so
    {"operation": "select", "where": _where(("id", "~", "3"))}, {"operation": "select", "table": _named("")}, {"operation": "other"},
    {"operation": "select", "table": {"__rl": True, "mode": "name", "value": "={{ $json.table }}"}}])  # a name nobody could quote
def test_what_no_statement_stands_for_is_left_to_the_person(given):
    (kind, _params), notes, _said = one("postgres", {**ORDERS, **given}, 2.5)
    assert kind == "code" and "postgres" in notes


@needs_pg
def test_the_statements_do_what_they_say():
    """Made of n8n's own settings and run: rows put in, one changed, one put over another, read, and deleted."""
    schema, values = f"fy_{secrets.token_hex(6)}", {**PG, "password": pg_password()}
    at = {"schema": _named(schema), "table": _named('odd "t" 100%')}

    def go(given, items=None):
        made = one("postgres", {**at, **given}, 2.5)[0][1]
        outcome, record = run("postgres", values, made, items)
        assert outcome.status == "success", record.error
        return [item["json"] for item in record.outputs["main"]]

    def define(**columns):
        return {"mappingMode": "defineBelow", "value": columns, "matchingColumns": ["id"]}

    run("postgres", values, {"query": f'CREATE SCHEMA {schema}'})
    try:
        run("postgres", values, {"query": f'CREATE TABLE {schema}."odd ""t"" 100%%" (id int PRIMARY KEY, name text, paid boolean, "100%%" text)'})
        items = [{"json": {"id": 1, "name": "Ada's"}}, {"json": {"id": 2, "name": "50 % off"}}]
        made = go({"operation": "insert", "columns": define(**{"id": "={{ $json.id }}", "name": "={{ $json.name }}", "paid": True, "100%": None})}, items)
        assert made == [{"id": 1, "name": "Ada's", "paid": True, "100%": None}, {"id": 2, "name": "50 % off", "paid": True, "100%": None}]
        assert go({"operation": "update", "columns": define(id="2", name="half")})[0]["name"] == "half"
        assert go({"operation": "upsert", "columns": define(id="2", name="whole", paid=False)}) == [{"id": 2, "name": "whole", "paid": False, "100%": None}]
        found = go({"operation": "select", "where": _where(("name", "LIKE", "%o%"), ("id", "<", "5")), "sort": {"values": [{"column": "id", "direction": "DESC"}]},
                    "options": {"outputColumns": ["id", "name"]}})
        assert found == [{"id": 2, "name": "whole"}]
        go({"operation": "deleteTable", "deleteCommand": "delete", "where": _where(("id", "equal", "2"))})
        assert [row["id"] for row in go({"operation": "select", "returnAll": True})] == [1]
    finally:
        run("postgres", values, {"query": f"DROP SCHEMA {schema} CASCADE"})
