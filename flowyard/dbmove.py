# SPDX-License-Identifier: AGPL-3.0-or-later
"""The copy of every row into another database (plan 48; spec 2026-12-05 database move; the idea from the owner's
Jellyscope, Settings → Database).

- The target is migrated to head first (`prepare`) and must hold no rows of Flowyard's (`holds_data` names the tables
  that do: never written over).
- `copy` runs in one transaction of the target: the tables in the order of their foreign keys
  (`Base.metadata.sorted_tables`), a thousand rows at a time, values as SQLAlchemy reads them (secrets stay encrypted
  with the instance's key). A column whose foreign key closes a circle (`use_alter`) or points at its own table is
  written after every row is in. The counts of each table are compared before the commit; PostgreSQL's sequences are
  set past the largest id. A failure rolls the whole copy back (`MoveFailed` names the table).
- `empty` deletes every Flowyard row of the target (a move that failed after its copy was committed)."""
from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, Table, bindparam, delete, func, inspect, make_url, null, select, text
from sqlalchemy.sql import sqltypes
from sqlalchemy.engine import Connection

from . import dbmigrate
from .db import make_engine, sqlite_filename
from .models import Base

BATCH = 1000
# Tables whose rows may be megabytes each (a step's data, a paused run's snapshot): a few at a time, so the copy never
# holds gigabytes (review of plans 48 and 49, I4)
WIDE = frozenset({"execution_steps", "executions", "approvals"})
WIDE_BATCH = 25


class MoveFailed(Exception):
    def __init__(self, table: str | None, detail: str) -> None:
        super().__init__(f"{table}: {detail}" if table else detail)
        self.table, self.detail = table, detail


@dataclasses.dataclass(frozen=True)
class MoveReport:
    tables: int
    rows: int


def prepare(url: str) -> None:
    """The target with Flowyard's schema, as the newest version has it."""
    dbmigrate.upgrade_to_head(url)


def _tables() -> list[Table]:
    return list(Base.metadata.sorted_tables)


def holds_data(url: str) -> list[str]:
    """Flowyard's tables of the database at `url` that have rows (Alembic's own left out). An SQLite file that is not
    there holds nothing and is not made by looking (one would count as chosen at the next start)."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and not Path(sqlite_filename(parsed) or "").exists():
        return []
    engine = make_engine(url)
    try:
        present = set(inspect(engine).get_table_names())
        with engine.connect() as connection:
            return [table.name for table in _tables() if table.name in present
                    and connection.scalar(select(func.count()).select_from(table))]
    finally:
        engine.dispose()


def _later(table: Table) -> list[str]:
    """The columns written after every row is in: a foreign key that closes a circle or points at its own table."""
    return [column.name for column in table.columns
            if any(key.use_alter or key.column.table is table for key in column.foreign_keys)]


def _insert(connection: Connection, table: Table, rows: list[dict[str, Any]]) -> None:
    connection.execute(table.insert(), rows)


def _primary(table: Table) -> list[str]:
    return [column.name for column in table.primary_key.columns]


def batch_for(table: Table) -> int:
    return WIDE_BATCH if table.name in WIDE else BATCH


def _copy_table(source: Connection, target: Connection, table: Table, later: list[str],
                kept: list[tuple[Table, dict[str, Any]]], wrote: Callable[[int], None]) -> int:
    keys = _primary(table)
    # an SQL NULL of a JSON column read as None would be written as JSON null: which ones were NULL is read too,
    # and they are NULL again after (review of plans 48 and 49, M1)
    nullable_json = [column.name for column in table.columns if isinstance(column.type, sqltypes.JSON) and column.nullable]
    marks = [table.c[name].is_(None).label(f"__null_{name}") for name in nullable_json]
    query = select(table, *marks)
    query = query.order_by(*[table.c[name] for name in keys]) if keys else query
    copied, size = 0, batch_for(table)
    nulls: dict[str, list[dict[str, Any]]] = {name: [] for name in nullable_json}
    result = source.execution_options(stream_results=True, yield_per=size).execute(query)
    for chunk in result.mappings().partitions(size):
        rows = []
        for found in chunk:
            row = {column.name: found[column.name] for column in table.columns}
            for name in nullable_json:
                if found[f"__null_{name}"]:
                    nulls[name].append({name: row[name] for name in keys})
            rows.append(row)
        for row in rows:
            postponed = {name: row[name] for name in later if row.get(name) is not None}
            if postponed:
                kept.append((table, {**{name: row[name] for name in keys}, **postponed}))
                row.update(dict.fromkeys(postponed))
        _insert(target, table, rows)
        copied += len(rows)
        wrote(len(rows))
    for name, wanted in nulls.items():
        if len(keys) == 1:  # in chunks: most runs have no answer (response NULL)
            ids = [one[keys[0]] for one in wanted]
            for start in range(0, len(ids), BATCH):
                target.execute(table.update().where(table.c[keys[0]].in_(ids[start:start + BATCH]))
                               .values({name: null()}))
            continue
        for one in wanted:
            target.execute(table.update().where(*[table.c[key] == value for key, value in one.items()])
                           .values({name: null()}))
    return copied


def _set_later(target: Connection, kept: list[tuple[Table, dict[str, Any]]]) -> None:
    for table, row in kept:
        keys = _primary(table)
        where = [table.c[name] == bindparam(f"key_{name}") for name in keys]
        values = {name: value for name, value in row.items() if name not in keys}
        target.execute(table.update().where(*where).values(**values), {f"key_{name}": row[name] for name in keys})


def _last_number(source: Connection, table: Table, column: str) -> int:
    """The last number the source gave in the table, also to a row deleted since; 0 for none (or an SQLite table that
    gives its numbers again)."""
    asked = "SELECT seq FROM sqlite_sequence WHERE name = :table" if source.dialect.name == "sqlite" else \
        "SELECT pg_sequence_last_value(pg_get_serial_sequence(:table, :column))"  # null for a column without a sequence
    return source.scalar(text(asked), {"table": table.name, "column": column}) or 0


def _sequences(source: Connection, target: Connection) -> None:
    """Numbers go on in the target where they were: past the largest id, and past those of rows deleted since, which steps
    of a version or a waiting run may still name (the credential of a step was another one after a move)."""
    for table in _tables():
        keys = list(table.primary_key.columns)
        if len(keys) != 1 or keys[0].type.python_type is not int or not keys[0].autoincrement:
            continue
        name = keys[0].name
        last = max(target.scalar(select(func.max(table.c[name]))) or 0, _last_number(source, table, name))
        if not last:
            continue
        told = {"table": table.name, "column": name, "last": last}
        if target.dialect.name != "sqlite":
            target.execute(text("SELECT setval(pg_get_serial_sequence(:table, :column), :last)"), told)
        elif table.dialect_options["sqlite"]["autoincrement"]:
            if not target.execute(text("UPDATE sqlite_sequence SET seq = :last WHERE name = :table"), told).rowcount:
                target.execute(text("INSERT INTO sqlite_sequence (name, seq) VALUES (:table, :last)"), told)


@contextlib.contextmanager
def _snapshot(source: Engine) -> Any:
    """A connection that reads the source as it was at one moment: PostgreSQL's REPEATABLE READ, SQLite's own
    transaction (review of plans 48 and 49, I2: a row written meanwhile never half-arrives)."""
    with source.connect() as reading:
        if source.dialect.name == "postgresql":
            reading = reading.execution_options(isolation_level="REPEATABLE READ")
            with reading.begin():
                yield reading
        else:
            reading.exec_driver_sql("BEGIN")
            try:
                yield reading
            finally:
                reading.exec_driver_sql("ROLLBACK")


def copy(source: Engine, target_url: str, *,
         progress: Callable[[str, int, int], None] = lambda _table, _written, _every: None) -> MoveReport:
    """Every row of `source` into the target at `target_url` (prepared, empty), whole or not at all. `progress(table,
    rows written, rows of every table)` at each table's start and after each of its batches (plan 55: the move live;
    the rows of all are counted in the snapshot first)."""
    tables = _tables()
    engine = make_engine(target_url)
    written, current = 0, None
    try:
        with _snapshot(source) as reading, engine.begin() as writing:
            kept: list[tuple[Table, dict[str, Any]]] = []
            every = sum(reading.scalar(select(func.count()).select_from(table)) or 0 for table in tables)

            def wrote(rows: int) -> None:
                nonlocal written
                written += rows
                progress(current, written, every)

            for table in tables:
                current = table.name
                progress(current, written, every)
                copied = _copy_table(reading, writing, table, _later(table), kept, wrote)
                there = writing.scalar(select(func.count()).select_from(table))
                if there != copied:
                    raise MoveFailed(table.name, f"{copied} rows read, {there} written")
            current = None
            _set_later(writing, kept)
            _sequences(reading, writing)
    except MoveFailed:
        raise
    except Exception as error:  # noqa: BLE001 - the transaction rolled back: said with the table it stopped at
        first_line = (str(error).splitlines() or [""])[0][:300]
        raise MoveFailed(current, f"{type(error).__name__}: {first_line}") from None
    finally:
        engine.dispose()
    return MoveReport(len(tables), written)


def empty(target_url: str) -> None:
    """Every Flowyard row of the target deleted, the tables in reverse order (their schema stays)."""
    engine = make_engine(target_url)
    try:
        present = set(inspect(engine).get_table_names())
        with engine.begin() as connection:
            for table in reversed(_tables()):
                if table.name in present:
                    for column in _later(table):
                        connection.execute(table.update().values({column: None}))
                    connection.execute(delete(table))
    finally:
        engine.dispose()
