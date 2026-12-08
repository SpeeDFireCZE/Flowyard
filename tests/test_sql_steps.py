# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostgreSQL and MySQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 7): a query with the item's
values as parameters (never in its text); rows as items, or the count of rows changed. PostgreSQL against the
test server; MySQL with PyMySQL's connection made up."""
from __future__ import annotations

import datetime
import decimal
import os
import secrets
import time
from pathlib import Path

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.nodes.services import sql
from tests._engine import context, definition, edge, node
from tests.conftest import _pg_host, _pg_user, pg_password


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


# the test server's password file, as ./run_tests.sh exports it (never read here, libpq reads it)
needs_pg = pytest.mark.skipif(not (os.environ.get("PGPASSFILE") and Path(os.environ["PGPASSFILE"]).exists()),
                              reason="no PostgreSQL server for the tests (PGPASSFILE)")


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
    assert outcome.status == "error" and "QueryCanceled" in record.error["values"]["detail"]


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
    assert record.error["message"] == "The connection was refused: {detail}"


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

        def param(self, name, _index):
            return self.params.get(name)

    assert sql._query(Given(query="select %s, %s", parameters=[{"value": "x"}], parameters_list=[1, 2]), 0) == \
        ("select %s, %s", [1, 2])
    assert sql._query(Given(query="select %s", parameters=[{"value": "x"}], parameters_list=""), 0) == \
        ("select %s", ["x"])
    with pytest.raises(StepFailed):
        sql._query(Given(query="select %s", parameters=[], parameters_list="not a list"), 0)
    assert "parameters_list" in [param["name"] for param in sql.Postgres.params]
