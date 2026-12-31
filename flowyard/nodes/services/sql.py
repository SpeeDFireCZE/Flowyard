# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostgreSQL and MySQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 7): a query for each item,
its values as parameters (%s in the query; PostgreSQL gets them apart from its text, PyMySQL writes them into it,
escaped), to the address the guard checked (the host's name kept for TLS); rows as items, read in parts as they come
(100 000 or 10 MB at most), or the count of rows changed. Each query is its own transaction and may take as long as the
step says. Only the credential's own values sign in: never the server's password file, client certificate or Kerberos ticket
(review of plan 22)."""
from __future__ import annotations

import base64
import datetime
import decimal
import json
import os
import socket
import ssl
import time
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pymysql
import pymysql.cursors
from psycopg.types.datetime import DateLoader, TimestampLoader, TimestamptzLoader
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range
from psycopg.types.string import TextLoader

from ...engine import StepFailed
from ...engine.numbers import number
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from ..values import Columns
from . import address, connected, port_of, seconds_left

NO_QUERY = N_("Fill in the query.")
BAD_PARAMETERS = N_("The parameters are a list of values, one for each %s of the query.")
TOO_MANY_ROWS = N_("The query gives more than {rows} rows or {mb} MB.")
TOO_LONG = N_("The query did not end in time.")
SAME_NAMES = N_("Several columns of the answer have one name: the last of them keeps it, those before it are {names}.")
MAX_ROWS = 100_000
MAX_BYTES = 10 * 2**20  # as HTTP Request's answer: what the rows' values take as text, about
MOST_RECEIVED = 64 * 2**20  # of an answer the library takes whole: one field may have a gigabyte
LATER = 2.0  # seconds more than PostgreSQL itself has for an answer
FIRST_PART, PART = 10, 1000
NO_CLIENT_FILE = "/nonexistent/flowyard-no-client-file"  # libpq looks for none of the server's own files


# --- values -----------------------------------------------------------------------------------------------------------

def _span(value: datetime.timedelta) -> str:
    """A time or a time span; one below zero with a sign: Python's "-1 day, 23:00:00" is no hour to anybody."""
    return str(value) if value >= datetime.timedelta(0) else f"-{abs(value)}"


def _range(value: Range[Any]) -> str:
    """Its two ends; a side without one is empty."""
    if value.isempty:
        return "empty"
    low, high = ("" if end is None else str(_jsonable(end)) for end in (value.lower, value.upper))
    return f"{value.bounds[0]}{low}, {high}{value.bounds[1]}"


def _jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, datetime.timedelta):
        return _span(value)
    if isinstance(value, Range):
        return _range(value)
    if isinstance(value, Multirange):
        return "{" + ", ".join(map(_range, value)) + "}"
    if isinstance(value, bytes | bytearray | memoryview):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, list | tuple):
        return [_jsonable(one) for one in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(one) for key, one in value.items()}
    return value


def _lenient(loader: type) -> type:
    """psycopg's reading of a date; one Python has none for (infinity, before our era) stays as the server wrote it, where
    it failed the whole query."""
    class Loader(loader):  # type: ignore[misc]
        def load(self, data: Any) -> Any:
            try:
                return super().load(data)
            except psycopg.DataError:
                return bytes(data).decode()

    return Loader


class _Filled(TextLoader):
    """A char(10) without the blanks that fill it: to the database itself they are nothing (plan 95)."""

    def load(self, data: Any) -> Any:
        found = super().load(data)
        return found.rstrip(" ") if isinstance(found, str) else found


LOADERS = {"date": _lenient(DateLoader), "timestamp": _lenient(TimestampLoader), "timestamptz": _lenient(TimestamptzLoader),
           "bpchar": _Filled}


def _parameter(value: Any) -> Any:
    """A value for a query: an object, and a list with one in it, as JSON (jsonb takes it); a plain list stays one (ANY)."""
    if isinstance(value, dict) or (isinstance(value, list) and any(isinstance(one, dict | list) for one in value)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _query(ctx: StepContext, index: int) -> tuple[str, list[Any]]:
    query = ctx.text("query", index)
    if not query:
        raise StepFailed(NO_QUERY)
    whole = ctx.param("parameters_list", index, dates=True)  # one expression giving the whole list (version 1's way; review I3)
    parameters = whole if whole not in (None, "") else ctx.param("parameters", index, dates=True)
    if parameters in (None, ""):
        parameters = []
    if not isinstance(parameters, list):
        raise StepFailed(BAD_PARAMETERS)
    # rows of a value (plan 66); a plain list as a custom step's SQL block gives it, or version 1 gave it
    return query, [_parameter(one["value"] if isinstance(one, dict) and set(one) == {"value"} else one)
                   for one in parameters]


# --- answers ----------------------------------------------------------------------------------------------------------

def _too_many() -> StepFailed:
    return StepFailed(TOO_MANY_ROWS, rows="100 000", mb=MAX_BYTES // 2**20)


def _rows(ctx: StepContext, cursor: Any, next_one: Callable[[], None]) -> list[Any]:
    """The rows of a cursor that reads them in parts, until a cap (StepFailed past it): a few first, each part by what came
    before it (a thousand rows with a document in each were 3 GB of memory at once; audit of 24. 12. 2026)."""
    given = [column[0] for column in cursor.description]
    names = Columns(given).names
    if len(set(given)) < len(given) and "same_names" not in ctx.kept:
        ctx.kept["same_names"] = True  # once, not for every item
        ctx.say(SAME_NAMES, names=", ".join(own for own, name in zip(names, given) if own != name))
    rows: list[Any] = []
    size, part = 0, FIRST_PART
    while True:
        next_one()
        batch = cursor.fetchmany(part)
        for row in batch:
            values = {name: _jsonable(value) for name, value in zip(names, row)}
            size += sum(len(name) + len(str(value)) + 8 for name, value in values.items())
            rows.append({"json": values})
        if len(rows) > MAX_ROWS or size > MAX_BYTES:
            raise _too_many()
        if len(batch) < part:
            return rows
        part = min(4 * part, PART)


def _answer(ctx: StepContext, cursor: Any, item: dict[str, Any], next_one: Callable[[], None]) -> list[Any]:
    if cursor.description:
        return _rows(ctx, cursor, next_one)
    return [{**item, "json": {**item.get("json", {}), "sql": {"rows_changed": max(0, cursor.rowcount or 0)}}}]


def _postgres(ctx: StepContext, connection: Any, query: str, parameters: list[Any], item: dict[str, Any], seconds: float,
              next_one: Callable[[], None]) -> list[Any]:
    """A query that gives rows through a cursor on the server (read in parts); one that does not (DECLARE takes
    only SELECT, VALUES and TABLE) through an ordinary one, back from a savepoint."""
    # the server too stops then: it does not see that the connection has ended
    connection.execute(f"SET LOCAL statement_timeout = {int(seconds * 1000)}")
    said = connection.info.parameter_status
    if not (said("DateStyle") or "ISO").startswith("ISO"):  # a database's own way of dates: psycopg reads this one alone
        connection.execute("SET LOCAL datestyle = ISO")
    if said("IntervalStyle") not in (None, "postgres"):
        connection.execute("SET LOCAL intervalstyle = postgres")
    next_one()
    try:
        with connection.transaction():
            cursor = connection.cursor(name="flowyard_rows")
            cursor.execute(query, parameters)
    except psycopg.Error:
        cursor = connection.cursor()
        cursor.execute(query, parameters)
    with cursor:
        return _answer(ctx, cursor, item, next_one)


def _seconds(ctx: StepContext, index: int) -> float:
    """How long the database may take for each of its answers: what the step says, a minute when that is no number, and
    never past the run's end."""
    given = number(ctx.param("timeout_seconds", index))
    return max(1.0, min(60 if given is None else given, ctx.run.deadline - time.monotonic()))


def _postgres_tls(values: dict[str, str]) -> dict[str, Any]:
    mode = values.get("ssl") or "prefer"
    if mode == "verify-full":  # the certificate and the host's name, against the system's authorities
        return {"sslmode": "verify-full", "sslrootcert": "system"}
    return {"sslmode": mode}


def _mysql_tls(values: dict[str, str]) -> dict[str, Any]:
    mode = values.get("ssl") or "preferred"
    if mode == "disabled":
        return {"ssl_disabled": True}
    if mode in ("required", "verify_identity"):
        context = ssl.create_default_context()
        if mode == "required":  # encrypted, the certificate not checked (as MySQL's own REQUIRED)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        return {"ssl": context}
    return {}  # preferred: PyMySQL's own, TLS when the server offers it


_PARAMS = [
    {"name": "query", "label": N_("Query"), "kind": "text", "default": "", "required": True, "lines": 6, "code": True,
     "hint": N_("Write %s in place of a value and put the value below. Insert does both for you. A percent sign is written %%.")},
    # rows of a value (plan 66; version 1: a JSON list): one whole expression keeps its type ({{ 5 }}, {{ null }})
    {"name": "parameters", "label": N_("Parameters"), "kind": "rows", "max": 200, "default": [],
     "hint": N_("One value for each %s, in their order, such as {{ json.id }}."),
     "columns": [{"name": "value", "label": N_("Value"), "kind": "text"}]},
    {"name": "parameters_list", "label": N_("All the parameters from one expression"), "kind": "text", "default": "",
     "hint": N_("An expression giving the list, such as {{ json.ids }}; taken instead of the rows.")},
    {"name": "timeout_seconds", "label": N_("Timeout (seconds)"), "kind": "number", "within": (1, 7200), "default": 60,
     "hint": N_("How long the database may take for an answer, at most as long as the run.")},
]


def _holding(language: str) -> list[dict[str, Any]]:
    """The parameters, the query in the database's own language: Insert reads its quotes and comments (settings/languages.js)."""
    query, *others = _PARAMS
    return [{**query, "holds": language}, *others]


class Postgres(NodeType):
    type = "postgres"
    type_version = 2  # the parameters became rows (plan 66; step_versions.py)
    section = "databases"
    label = N_("PostgreSQL")
    description = N_("Runs a query on PostgreSQL and gives its rows.")
    group = "action"
    credential_slots = [{"name": "database", "label": N_("Database"), "types": ["postgres"]}]
    params = _holding("sql")

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("database")
        query, parameters = _query(ctx, index)
        port, seconds = port_of(values, 5432), _seconds(ctx, index)
        pinned = address(ctx, values["host"], port)
        with connected(ctx, values, (psycopg.Error, OSError), TOO_LONG, (MOST_RECEIVED, _too_many())) as held:
            try:
                with psycopg.connect(host=values["host"], hostaddr=pinned, port=port, dbname=values.get("database"),
                                     user=values.get("user"), password=values.get("password") or "",
                                     passfile=os.devnull, sslcertmode="disable", sslcert=NO_CLIENT_FILE,
                                     sslkey=NO_CLIENT_FILE, gssencmode="disable", require_auth="!gss,!sspi",
                                     connect_timeout=int(seconds_left(ctx)), autocommit=False,
                                     **_postgres_tls(values)) as connection:
                    held.add(socket.socket(fileno=os.dup(connection.fileno())))  # libpq's own has no object to hold
                    for name, loader in LOADERS.items():
                        connection.adapters.register_loader(name, loader)
                    began = time.monotonic()
                    # a little more than the server has: its own word comes first, unless it says nothing any more
                    found = _postgres(ctx, connection, query, parameters, item, seconds, lambda: held.within(seconds + LATER))
                    held.within(seconds + LATER)
                    connection.commit()
            except psycopg.errors.QueryCanceled:
                if time.monotonic() - began < seconds:  # somebody ended it on the server
                    raise
                raise StepFailed(TOO_LONG) from None
        return {"main": found}


class Mysql(NodeType):
    type = "mysql"
    type_version = 2  # the parameters became rows (plan 66; step_versions.py)
    section = "databases"
    label = N_("MySQL")
    description = N_("Runs a query on MySQL or MariaDB and gives its rows.")
    group = "action"
    credential_slots = [{"name": "database", "label": N_("Database"), "types": ["mysql"]}]
    params = _holding("mysql")

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("database")
        query, parameters = _query(ctx, index)
        port, seconds = port_of(values, 3306), _seconds(ctx, index)
        pinned = address(ctx, values["host"], port)
        longest = int(seconds) + 5  # Held ends it before, in the step's words
        with connected(ctx, values, (pymysql.MySQLError, OSError), TOO_LONG, (MOST_RECEIVED, _too_many())) as held:
            connection = pymysql.connect(host=values["host"], port=port, user=values.get("user"),
                                         password=values.get("password") or "", database=values.get("database") or None,
                                         connect_timeout=int(seconds_left(ctx)), read_timeout=longest,
                                         write_timeout=longest, defer_connect=True, autocommit=False,
                                         local_infile=False, **_mysql_tls(values))
            if getattr(connection, "ctx", None) is not None:
                held.tls(connection.ctx)
            held.within(seconds)
            connection.connect(held.connect(pinned, port, seconds_left(ctx)))  # the checked address
            try:
                cursor = connection.cursor(pymysql.cursors.SSCursor)  # rows as they come
                held.within(seconds)
                try:
                    cursor.execute(query, parameters)
                except (TypeError, ValueError):  # a % the parameters do not fill
                    raise StepFailed(BAD_PARAMETERS) from None
                found = _answer(ctx, cursor, item, lambda: held.within(seconds))
                cursor.close()
                held.within(seconds)  # an answer as any other: cut, it would be done, and a Retry would do it again
                connection.commit()
            finally:
                connection.close()
        return {"main": found}


STEPS: tuple[type[NodeType], ...] = (Postgres, Mysql)
