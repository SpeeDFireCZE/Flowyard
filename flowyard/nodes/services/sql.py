# SPDX-License-Identifier: AGPL-3.0-or-later
"""PostgreSQL and MySQL (spec 2026-11-29-flowyard-services-design.md; plan 22, Task 7): a query for each item,
its values as parameters (%s in the query; never pasted into its text), to the address the guard checked
(the host's name kept for TLS); rows as items, read in parts as they come (100 000 or 10 MB at most), or the
count of rows changed. Each query is its own transaction. Only the credential's own values sign in: never the
server's password file, client certificate or Kerberos ticket (review of plan 22)."""
from __future__ import annotations

import base64
import datetime
import decimal
import os
import socket
import ssl
import uuid
from typing import Any

import psycopg
import pymysql
import pymysql.cursors

from ...engine import StepFailed
from ...i18n_keys import N_
from ..base import NodeType, StepContext
from . import address, failure, port_of, seconds_left

NO_QUERY = N_("Fill in the query.")
BAD_PARAMETERS = N_("The parameters are a list of values, one for each %s of the query.")
TOO_MANY_ROWS = N_("The query gives more than {rows} rows or {mb} MB.")
MAX_ROWS = 100_000
MAX_BYTES = 10 * 2**20  # as HTTP Request's answer: what the rows' values take as text, about
PART = 1000
NO_CLIENT_FILE = "/nonexistent/flowyard-no-client-file"  # libpq looks for none of the server's own files


def _jsonable(value: Any) -> Any:
    if isinstance(value, decimal.Decimal | uuid.UUID):
        return str(value)
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, bytes | bytearray | memoryview):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, list | tuple):
        return [_jsonable(one) for one in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(one) for key, one in value.items()}
    return value


def _query(ctx: StepContext, index: int) -> tuple[str, list[Any]]:
    query = str(ctx.param("query", index) or "").strip()
    if not query:
        raise StepFailed(NO_QUERY)
    whole = ctx.param("parameters_list", index)  # one expression giving the whole list (version 1's way; review I3)
    parameters = whole if whole not in (None, "") else ctx.param("parameters", index)
    if parameters in (None, ""):
        parameters = []
    if not isinstance(parameters, list):
        raise StepFailed(BAD_PARAMETERS)
    # rows of a value (plan 66); a plain list as a custom step's SQL block gives it, or version 1 gave it
    return query, [one["value"] if isinstance(one, dict) and set(one) == {"value"} else one for one in parameters]


def _rows(cursor: Any) -> list[Any]:
    """The rows of a cursor that reads them in parts, until a cap (StepFailed past it)."""
    names = [column[0] for column in cursor.description]
    rows: list[Any] = []
    size = 0
    while batch := cursor.fetchmany(PART):
        for row in batch:
            values = {name: _jsonable(value) for name, value in zip(names, row)}
            size += sum(len(name) + len(str(value)) + 8 for name, value in values.items())
            rows.append({"json": values})
        if len(rows) > MAX_ROWS or size > MAX_BYTES:
            raise StepFailed(TOO_MANY_ROWS, rows="100 000", mb=MAX_BYTES // 2**20)
    return rows


def _changed(cursor: Any, item: dict[str, Any]) -> list[Any]:
    return [{**item, "json": {**item.get("json", {}), "sql": {"rows_changed": max(0, cursor.rowcount or 0)}}}]


def _answer(cursor: Any, item: dict[str, Any]) -> list[Any]:
    return _rows(cursor) if cursor.description else _changed(cursor, item)


def _postgres(connection: Any, query: str, parameters: list[Any], item: dict[str, Any], seconds: float) -> list[Any]:
    """A query that gives rows through a cursor on the server (read in parts); one that does not (DECLARE takes
    only SELECT, VALUES and TABLE) through an ordinary one, back from a savepoint."""
    connection.execute(f"SET LOCAL statement_timeout = {int(seconds * 1000)}")
    try:
        with connection.transaction():
            cursor = connection.cursor(name="flowyard_rows")
            cursor.execute(query, parameters)
    except psycopg.Error:
        cursor = None
    if cursor is not None:
        try:
            return _rows(cursor) if cursor.description else _changed(cursor, item)
        finally:
            cursor.close()
    with connection.cursor() as plain:
        plain.execute(query, parameters)
        return _answer(plain, item)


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
     "hint": N_("Values of the item as parameters: %s in the query, their values below (%% for a percent sign).")},
    # rows of a value (plan 66; version 1: a JSON list): one whole expression keeps its type ({{ 5 }}, {{ null }})
    {"name": "parameters", "label": N_("Parameters"), "kind": "rows", "max": 200, "default": [],
     "hint": N_("One value for each %s, in their order, such as {{ json.id }}."),
     "columns": [{"name": "value", "label": N_("Value"), "kind": "text"}]},
    {"name": "parameters_list", "label": N_("All the parameters from one expression"), "kind": "text", "default": "",
     "hint": N_("An expression giving the list, such as {{ json.ids }}; taken instead of the rows.")},
]


class Postgres(NodeType):
    type = "postgres"
    type_version = 2  # the parameters became rows (plan 66; step_versions.py)
    section = "databases"
    label = N_("PostgreSQL")
    description = N_("Runs a query on PostgreSQL and gives its rows.")
    group = "action"
    credential_slots = [{"name": "database", "label": N_("Database"), "types": ["postgres"]}]
    params = _PARAMS

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("database")
        query, parameters = _query(ctx, index)
        port = port_of(values, 5432)
        pinned = address(ctx, values["host"], port)
        seconds = seconds_left(ctx)
        try:
            with psycopg.connect(host=values["host"], hostaddr=pinned, port=port, dbname=values.get("database"),
                                 user=values.get("user"), password=values.get("password") or "",
                                 passfile=os.devnull, sslcertmode="disable", sslcert=NO_CLIENT_FILE,
                                 sslkey=NO_CLIENT_FILE, gssencmode="disable", require_auth="!gss,!sspi",
                                 connect_timeout=max(1, int(seconds)), autocommit=False,
                                 **_postgres_tls(values)) as connection:
                found = _postgres(connection, query, parameters, item, seconds)
                connection.commit()
        except (psycopg.Error, OSError) as error:
            raise failure(error) from None
        return {"main": found}


class Mysql(NodeType):
    type = "mysql"
    type_version = 2  # the parameters became rows (plan 66; step_versions.py)
    section = "databases"
    label = N_("MySQL")
    description = N_("Runs a query on MySQL or MariaDB and gives its rows.")
    group = "action"
    credential_slots = [{"name": "database", "label": N_("Database"), "types": ["mysql"]}]
    params = _PARAMS

    @classmethod
    def run_item(cls, ctx: StepContext, index: int, item: dict[str, Any]) -> Any:
        values = ctx.credential("database")
        query, parameters = _query(ctx, index)
        port = port_of(values, 3306)
        pinned = address(ctx, values["host"], port)
        seconds = seconds_left(ctx)
        try:
            connection = pymysql.connect(host=values["host"], port=port, user=values.get("user"),
                                         password=values.get("password") or "", database=values.get("database") or None,
                                         connect_timeout=max(1, int(seconds)), read_timeout=max(1, int(seconds)),
                                         write_timeout=max(1, int(seconds)), defer_connect=True, autocommit=False,
                                         local_infile=False, **_mysql_tls(values))
            connection.connect(socket.create_connection((pinned, port), timeout=seconds))  # the checked address
            try:
                cursor = connection.cursor(pymysql.cursors.SSCursor)  # rows as they come
                try:
                    cursor.execute(query, parameters)
                except (TypeError, ValueError):  # a % the parameters do not fill
                    raise StepFailed(BAD_PARAMETERS) from None
                found = _answer(cursor, item)
                cursor.close()
                connection.commit()
            finally:
                connection.close()
        except (pymysql.MySQLError, OSError) as error:
            raise failure(error) from None
        return {"main": found}


STEPS: tuple[type[NodeType], ...] = (Postgres, Mysql)
