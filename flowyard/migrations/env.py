# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alembic environment: runs migrations on the connection flowyard.dbmigrate hands over,
or (for developers using the alembic command) on FLOWYARD_DATABASE_URL.

For authors of migrations, on SQLite: migrations run with foreign keys OFF (see
flowyard.dbmigrate._prepare_sqlite). A batch_alter_table rebuild of a parent table such as
users is therefore safe - with them on, its DROP TABLE would delete the child rows through ON
DELETE CASCADE. The flip side: within a step nothing cascades and nothing refuses a row that
points nowhere. After every step PRAGMA foreign_key_check runs, and a step that leaves such a
row fails, and the whole run with it is rolled back (one transaction); delete or fix the child
rows yourself in the same step."""
from __future__ import annotations

import os

from alembic import context

from flowyard.dbmigrate import check_foreign_keys, migration_engine
from flowyard.models import Base, UTCDateTime

config = context.config
target_metadata = Base.metadata


def render_item(type_, obj, autogen_context):
    """Write UTCDateTime as a plain timezone-aware DateTime in migration files."""
    if type_ == "type" and isinstance(obj, UTCDateTime):
        return "sa.DateTime(timezone=True)"
    return False


def _check_step(*, ctx, step, heads, run_args) -> None:
    """After every step, before the commit."""
    check_foreign_keys(ctx.connection, step.up_revision_id)


def _configure_and_run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True,
                      compare_type=True, render_item=render_item, on_version_apply=[_check_step])
    with context.begin_transaction():
        context.run_migrations()


def run_migrations() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _configure_and_run(connection)
        return
    url = os.environ.get("FLOWYARD_DATABASE_URL")
    if not url:
        raise SystemExit("Set FLOWYARD_DATABASE_URL to the database to work on.")
    engine = migration_engine(url)
    try:
        with engine.connect() as conn:
            _configure_and_run(conn)
            conn.commit()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (SQL script) migrations are not supported.")
run_migrations()
