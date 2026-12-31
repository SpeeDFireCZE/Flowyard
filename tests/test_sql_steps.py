# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostgreSQL and MySQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 7): a query with the item's
values as parameters (never in its text); rows as items, or the count of rows changed. PostgreSQL against the
test server; MySQL with PyMySQL's connection made up."""
from __future__ import annotations

import datetime
import decimal
import os
import secrets
import threading
import time

import pytest
from psycopg.types.range import Range

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes import REGISTRY
from flowyard.nodes.services import sql
from tests._engine import context, definition, edge, node
from tests._speed import slower
from tests.conftest import _pg_host, _pg_user, needs_pg, pg_password
from tests.fakes import odd


# A credential carries its own password; the server's file is never used by the step (review of plan 22).
_test_password = pg_password
PG = {"host": _pg_host(), "port": "", "database": "postgres", "user": _pg_user(), "password": "", "ssl": "disable"}


def run(kind, values, params, items=None, allowed=(_pg_host(), "127.0.0.1"), deadline=60):
    given = Values(values, [values["host"]], kind, "Db")
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("q", kind, "Query", params, 200), credentials={"database": 4})], [edge("m", "q")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=items or [{"json": {}}],
                       context=context(allowed_hosts=list(allowed), credential=lambda _id: given,
                                       deadline=time.monotonic() + deadline), on_step=records.append)
    return outcome, records[-1]


@pytest.fixture
def pg():
    return {**PG, "password": _test_password()}


@needs_pg
def test_postgres_never_signs_in_with_the_server_s_own_secrets(pg, monkeypatch):
    seen = []
    real = sql.psycopg.connect
    monkeypatch.setattr(sql.psycopg, "connect", lambda **options: seen.append(options) or real(**options))
    outcome, record = run("postgres", PG, {"query": "SELECT 1 AS one"})  # no password in the credential
    assert outcome.status == "error" and record.error["message"] == "The service answered with an error: {detail}"
    assert seen[0]["passfile"] == os.devnull and seen[0]["sslcertmode"] == "disable"
    assert seen[0]["gssencmode"] == "disable" and "options" not in seen[0]  # SET LOCAL: poolers refuse options
    outcome, record = run("postgres", pg, {"query": "SELECT 1 AS one"})
    assert outcome.status == "success" and record.outputs["main"][0]["json"] == {"one": 1}


@needs_pg
def test_postgres_rows_come_in_parts_and_stop_at_the_cap(pg):
    # row 150 000 would fail: a step that read the whole answer first would meet it, one reading in parts stops sooner
    outcome, record = run("postgres", pg, {"query": "SELECT 1 / (150000 - g) AS x FROM generate_series(1, 200000) g"})
    assert outcome.status == "error" and record.error["message"] == "The query gives more than {rows} rows or {mb} MB."
    outcome, record = run("postgres", pg, {"query": "SELECT repeat('x', 1000) AS x FROM generate_series(1, 20000) g"})
    assert record.error["message"] == "The query gives more than {rows} rows or {mb} MB."
    outcome, record = run("postgres", pg, {"query": "SELECT pg_sleep(5)"}, deadline=2)
    assert outcome.status == "error" and record.error["message"] == "The query did not end in time."


def _told(kind, values, params):
    """The names of the steps a run went through whose database step gives its error to the next one, and how long it took."""
    given, began, records = Values(values, [values["host"]], kind, "Db"), time.monotonic(), []
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("q", kind, "Query", params, 200, settings={"on_error": "error_output"}), credentials={"database": 4}, type_version=2),
                       node("t", "noOp", "Tell somebody", None, 400)], [edge("m", "q"), edge("q", "t", "error")])
    outcome = walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(
        allowed_hosts=[_pg_host(), "127.0.0.1"], credential=lambda _id: given, deadline=began + 30), on_step=records.append)
    assert outcome.status == "success", outcome.error_values
    return [one.node_name for one in records if one.status == "success"], records[1].outputs["error"][0]["json"]["error"]["message"], \
        time.monotonic() - began


@needs_pg
def test_a_query_that_hangs_ends_with_its_own_time_not_the_run(pg):
    """It took all the run had: neither Retry nor the output Error came any more (review of the audit's changes)."""
    ran, said, took = _told("postgres", pg, {"query": "SELECT pg_sleep(20)", "timeout_seconds": 1})
    assert (ran, said) == (["Start", "Query", "Tell somebody"], "The query did not end in time.") and took < 5 * slower()
    way = odd.Proxy(_pg_host(), 5432)  # and with a server that says nothing any more, not even that
    with odd.listening(way) as port:
        threading.Timer(0.7, way.mute.set).start()
        ran, said, took = _told("postgres", {**pg, "host": "127.0.0.1", "port": str(port)}, {"query": "SELECT pg_sleep(20)", "timeout_seconds": 1})
    assert (ran, said) == (["Start", "Query", "Tell somebody"], "The query did not end in time.") and took < 8 * slower()
    assert [REGISTRY[kind].default("timeout_seconds") for kind in ("postgres", "mysql")] == [60, 60]  # as it has been


def test_a_mysql_that_says_nothing_ends_with_the_step_s_time():
    with odd.listening(odd.silent) as port:
        values = {"host": "127.0.0.1", "port": str(port), "user": "u", "password": "p", "database": "d", "ssl": "disabled"}
        ran, said, took = _told("mysql", values, {"query": "SELECT 1", "timeout_seconds": 1})
    assert (ran, said) == (["Start", "Query", "Tell somebody"], "The query did not end in time.") and took < 5 * slower()


def test_what_mysql_changed_is_confirmed_in_a_time_of_its_own():
    """It had what the query left of the Timeout: an UPDATE of 50 s whose COMMIT takes 12 was "did not end in time", and
    Retry did it once more (last review of the audit)."""
    done = []

    def answers(query):
        if query.startswith(("UPDATE", "COMMIT")):
            time.sleep(0.7)
            done.append(query)

    with odd.listening(odd.mysql(answers)) as port:
        values = {"host": "127.0.0.1", "port": str(port), "user": "u", "password": "p", "database": "d", "ssl": "disabled"}
        outcome, record = run("mysql", values, {"query": "UPDATE stock SET pieces = pieces - 1", "timeout_seconds": 1})
    assert outcome.status == "success" and record.outputs["main"][0]["json"] == {"sql": {"rows_changed": 5}}, record.error
    assert done == ["UPDATE stock SET pieces = pieces - 1", "COMMIT"]


@needs_pg
def test_what_postgres_changed_is_confirmed_in_a_time_of_its_own(pg, monkeypatch):
    import psycopg

    monkeypatch.setattr(sql, "LATER", 0.2)
    name = f"flowyard_test_commit_{secrets.token_hex(4)}"
    with psycopg.connect(host=pg["host"], user=pg["user"], password=pg["password"], dbname="postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        try:
            with psycopg.connect(host=pg["host"], user=pg["user"], password=pg["password"], dbname=name, autocommit=True) as made:
                made.execute("CREATE TABLE stock (pieces int)")
                made.execute("CREATE FUNCTION slow() RETURNS trigger LANGUAGE plpgsql AS 'BEGIN PERFORM pg_sleep(0.7); RETURN NULL; END'")
                made.execute("CREATE CONSTRAINT TRIGGER slow AFTER INSERT ON stock DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION slow()")
            outcome, record = run("postgres", {**pg, "database": name},
                                  {"query": "INSERT INTO stock SELECT 1 FROM (SELECT pg_sleep(0.7)) AS waits", "timeout_seconds": 1})
            assert outcome.status == "success" and record.outputs["main"][0]["json"] == {"sql": {"rows_changed": 1}}, record.error
        finally:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@needs_pg
def test_a_text_of_a_fixed_length_comes_without_what_fills_it(pg):
    """char(10) holds "ano" and seven blanks, which the database itself takes for nothing; a text keeps what it has."""
    query = "SELECT 'ano'::char(10) AS a, ARRAY['ano'::char(5), NULL] AS b, 'ano '::text AS c, 'ano '::varchar AS d, ' x'::char(4) AS e, NULL::char(3) AS f"
    outcome, record = run("postgres", pg, {"query": query})
    assert outcome.status == "success", record.error
    assert record.outputs["main"][0]["json"] == {"a": "ano", "b": ["ano", None], "c": "ano ", "d": "ano ", "e": " x", "f": None}


@needs_pg
def test_a_database_with_its_own_way_of_dates_is_read(pg):
    """The step broke at the first timestamptz or interval."""
    import psycopg

    name = f"flowyard_test_style_{secrets.token_hex(4)}"
    with psycopg.connect(host=pg["host"], user=pg["user"], password=pg["password"], dbname="postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")
        try:
            admin.execute(f"ALTER DATABASE {name} SET datestyle = 'German, DMY'")
            admin.execute(f"ALTER DATABASE {name} SET intervalstyle = 'postgres_verbose'")
            query = "SELECT '2026-12-25 10:00+00'::timestamptz AS at, '2026-12-25'::date AS day, '90 minutes'::interval AS span"
            outcome, record = run("postgres", {**pg, "database": name}, {"query": query})
            assert outcome.status == "success", record.error
            assert record.outputs["main"][0]["json"] == {**record.outputs["main"][0]["json"], "day": "2026-12-25", "span": "1:30:00"}
        finally:
            admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.mark.parametrize(("value", "text"), [
    (datetime.timedelta(hours=8), "8:00:00"), (datetime.timedelta(days=30), "30 days, 0:00:00"), (datetime.timedelta(hours=-1), "-1:00:00"),
    (Range(1, 5), "[1, 5)"), (Range(1, None), "[1, )"), (Range(empty=True), "empty"), (datetime.time(8), "08:00:00")])
def test_times_and_ranges_read_as_they_have_been(value, text):
    """Only what was no time to anybody ("-1 day, 23:00:00") is written another way: a workflow compares the text."""
    assert sql._jsonable(value) == text


@needs_pg
def test_postgres_rows_with_parameters_and_changes(pg):
    table = f"flowyard_test_step_{secrets.token_hex(4)}"
    try:
        outcome, record = run("postgres", pg, {"query": f"CREATE TABLE {table} (id int, name text, price numeric, at date)"})
        assert outcome.status == "success", outcome.error_values
        outcome, record = run("postgres", pg, {"query": f"INSERT INTO {table} VALUES (%s, %s, %s, %s)",
                                              "parameters": ["{{ json.id }}", "{{ json.name }}", "1.50", "2026-11-29"]},
                              items=[{"json": {"id": 1, "name": "O'Brien; DROP TABLE x"}}, {"json": {"id": 2, "name": "Ada"}}])
        assert outcome.status == "success" and record.outputs["main"][0]["json"]["sql"] == {"rows_changed": 1}
        outcome, record = run("postgres", pg, {"query": f"SELECT id, name, price, at FROM {table} WHERE id > %s ORDER BY id",
                                              "parameters": [0]})
        assert [one["json"] for one in record.outputs["main"]] == [
            {"id": 1, "name": "O'Brien; DROP TABLE x", "price": "1.50", "at": "2026-11-29"},
            {"id": 2, "name": "Ada", "price": "1.50", "at": "2026-11-29"}]
    finally:
        run("postgres", pg, {"query": f"DROP TABLE IF EXISTS {table}"})


@needs_pg
def test_a_query_error_and_a_host_not_allowed_say_so(pg):
    outcome, record = run("postgres", pg, {"query": "SELECT * FROM no_such_table_here"})
    assert outcome.status == "error" and record.error["message"] == "The service answered with an error: {detail}"
    assert pg["password"] not in str(record.error)
    outcome, record = run("postgres", pg, {"query": "SELECT 1"}, allowed=())
    assert record.error["message"] == "This address may not be called: {refused_said}"


def _listener():
    """A port that takes connections (PyMySQL's own is made up) until it is closed."""
    import socket
    import threading

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)

    def take():
        try:
            while True:
                listener.accept()[0].close()
        except OSError:
            return

    threading.Thread(target=take, daemon=True).start()
    return listener


class _Cursor:
    def __init__(self, log):
        self.log, self.description, self.rowcount = log, None, 0

    def execute(self, query, parameters):
        query % tuple(parameters or ())  # as PyMySQL puts the escaped values in: a lone % fails
        self.log.append((query, parameters))
        if query.startswith("SELECT"):
            self.description = [("id",), ("paid",), ("price",)]
        else:
            self.rowcount = 3

    def fetchmany(self, size):
        rows, self.rows = getattr(self, "rows", [(1, datetime.datetime(2026, 11, 29, 8, 0), decimal.Decimal("2.5"))]), []
        return rows

    def close(self):
        pass


class _Connection:
    def __init__(self, log):
        self.log, self.socket = log, None

    def connect(self, sock=None):
        self.socket = sock

    def cursor(self, kind=None):
        self.log.append(("cursor", kind))
        return _Cursor(self.log)

    def commit(self):
        self.log.append("commit")

    def close(self):
        if self.socket is not None:
            self.socket.close()


def test_mysql_with_parameters_through_the_checked_address(monkeypatch):
    listener = _listener()
    log, made = [], []

    def connect(**options):
        made.append(options)
        return _Connection(log)

    monkeypatch.setattr(sql.pymysql, "connect", connect)
    values = {"host": "127.0.0.1", "port": str(listener.getsockname()[1]), "database": "shop", "user": "ada",
              "password": "pa55", "ssl": "disabled"}
    outcome, record = run("mysql", values, {"query": "SELECT id, paid, price FROM orders WHERE id = %s",
                                           "parameters": ["{{ json.id }}"]}, items=[{"json": {"id": 1}}])
    assert outcome.status == "success" and log[1] == ("SELECT id, paid, price FROM orders WHERE id = %s", [1])
    assert log[0] == ("cursor", sql.pymysql.cursors.SSCursor)  # rows read as they come, not the whole answer first
    assert record.outputs["main"][0]["json"] == {"id": 1, "paid": "2026-11-29T08:00:00", "price": "2.5"}
    assert made[0]["host"] == "127.0.0.1" and made[0]["defer_connect"] is True and made[0]["database"] == "shop"
    outcome, record = run("mysql", values, {"query": "UPDATE orders SET paid = 1"})
    assert record.outputs["main"][0]["json"]["sql"] == {"rows_changed": 3} and "commit" in log
    listener.close()


def test_mysql_s_choices_of_tls_and_a_lone_percent_sign(monkeypatch):
    import ssl

    listener = _listener()
    made = []
    monkeypatch.setattr(sql.pymysql, "connect", lambda **options: made.append(options) or _Connection([]))
    values = {"host": "127.0.0.1", "port": str(listener.getsockname()[1]), "database": "shop", "user": "ada",
              "password": "pa55"}
    for choice in ("preferred", "required", "verify_identity", "disabled"):
        outcome, _ = run("mysql", {**values, "ssl": choice}, {"query": "UPDATE orders SET paid = 1"})
        assert outcome.status == "success", choice
    preferred, required, verified, disabled = made
    assert "ssl" not in preferred and not preferred.get("ssl_disabled")  # PyMySQL's own: TLS when the server has it
    assert required["ssl"].verify_mode == ssl.CERT_NONE and not required["ssl"].check_hostname
    assert verified["ssl"].verify_mode == ssl.CERT_REQUIRED and verified["ssl"].check_hostname
    assert disabled["ssl_disabled"] is True and "ssl" not in disabled
    outcome, record = run("mysql", {**values, "ssl": "disabled"}, {"query": "SELECT 'a % b'"})
    assert record.error["message"] == "The parameters are a list of values, one for each %s of the query."
    listener.close()


def test_the_parameters_may_be_one_expression_giving_the_list():  # review of plans 64-67, I3
    """Version 1 took the whole list from one expression ({{ json.ids }}); version 2 keeps that beside the rows."""
    from flowyard.engine import StepFailed
    from flowyard.nodes.services import sql

    class Given:
        def __init__(self, **params):
            self.params = params

        def param(self, name, _index, **_more):
            return self.params.get(name)

        def text(self, name, _index):
            return self.params.get(name)

    assert sql._query(Given(query="select %s, %s", parameters=[{"value": "x"}], parameters_list=[1, 2]), 0) == \
        ("select %s, %s", [1, 2])
    assert sql._query(Given(query="select %s", parameters=[{"value": "x"}], parameters_list=""), 0) == \
        ("select %s", ["x"])
    with pytest.raises(StepFailed):
        sql._query(Given(query="select %s", parameters=[], parameters_list="not a list"), 0)
    assert "parameters_list" in [param["name"] for param in sql.Postgres.params]
