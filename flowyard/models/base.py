# SPDX-License-Identifier: AGPL-3.0-or-later
"""Declarative base, naming convention, the column types of UTC datetimes and JSON, and text that sorts
the same on both databases."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, MetaData, String, types
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

from .. import strict_json

# Deterministic constraint names: migrations (and SQLite batch rebuilds) depend on them.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def code_point_string(length: int) -> String:
    """A VARCHAR that sorts by code point on both databases. SQLite compares text that way
    (BINARY); PostgreSQL by the database's collation, where en_US puts "ab" before "a c" and
    "marketing" before "Marketing", so its columns get the "C" collation, which is code point
    order for UTF-8. For names and their folded keys (text_keys), so that a sorted list and its
    pages are the same on SQLite and PostgreSQL."""
    return String(length).with_variant(String(length, collation="C"), "postgresql")


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetimes on every backend.

    PostgreSQL keeps the offset (timestamptz); SQLite stores naive text, so values are
    converted to UTC on the way in and get tzinfo=UTC back on the way out. A naive datetime
    is refused: it would silently mean "whatever the server's clock zone is"."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime given; use timezone-aware UTC datetimes")
        value = value.astimezone(UTC)
        if dialect.name == "sqlite":
            return value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class JSON(types.JSON):
    """JSON whose 1 made true is written (strict_json.same)."""

    def compare_values(self, x: Any, y: Any) -> bool:
        return strict_json.same(x, y)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
