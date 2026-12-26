# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every log rotates (plan 88)

- Each log has one setting: at so many MB or days, and how many older ones are kept.
- The application log rotated at a size, and with the task Rotate the log also at a time of day: it does after so many days
  where that was switched on. The task of that name looks at the other two logs every hour now.
- The API's log was kept for so many days. Now it is put aside after half of them, or a year, and so many older logs are kept
  that a request is there about as long as before. Where the task that deleted the old ones, which is no more, was switched
  off, it stays whole.
- workflows: which environment a person turned off, for a save leaves it off. The audit told that, and it rotates too.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-26 18:00:00.000000
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op

from flowyard.models.base import UTCDateTime

revision = '0058'
down_revision = '0057'
branch_labels = None
depends_on = None

SETTINGS = sa.table("settings", sa.column("key", sa.String), sa.column("value", sa.Text), sa.column("is_secret", sa.Boolean),
                    sa.column("updated_at", UTCDateTime))
APP, API, AUDIT = "log.rotation", "log.rotation.api", "log.rotation.audit"
TASKS = ("api_log", "log_rotation")
ENVIRONMENTS = ("uat", "production")


def _take(key: str) -> str | None:
    """The setting, which is no more."""
    value = op.get_bind().execute(sa.select(SETTINGS.c.value).where(SETTINGS.c.key == key)).scalar()
    op.execute(SETTINGS.delete().where(SETTINGS.c.key == key))
    return value


def _take_number(key: str) -> int | None:
    value = _take(key) or ""
    return int(value) if value.isdecimal() else None


def _take_object(key: str) -> dict[str, Any]:
    """The object kept as JSON; {} for none."""
    try:
        found = json.loads(_take(key) or "{}")
        return found if isinstance(found, dict) else {}
    except ValueError:
        return {}


def _put(key: str, value: Any) -> None:
    op.execute(SETTINGS.insert().values(key=key, value=value if isinstance(value, str) else json.dumps(value), is_secret=False,
                                        updated_at=datetime.now(UTC)))


def _stopped_by_hand() -> None:
    """Of each workflow the environments that a person's last switch turned off, as the audit has it."""
    events = sa.table("audit_events", sa.column("id", sa.Integer), sa.column("action", sa.String), sa.column("target_id", sa.String),
                      sa.column("details", sa.JSON))
    switched = sa.select(events.c.target_id, events.c.details).where(events.c.action == "workflow.environment_switched")
    last: dict[tuple[str, str], Any] = {}
    for workflow, details in op.get_bind().execute(switched.order_by(events.c.id)).all():
        last |= {(workflow, name): details[name] for name in ENVIRONMENTS if name in (details or {})}
    workflows = sa.table("workflows", sa.column("id", sa.Integer), *(sa.column(f"{name}_stopped", sa.Boolean) for name in ENVIRONMENTS))
    for (workflow, name), on in last.items():
        if on is False:
            op.execute(workflows.update().where(workflows.c.id == int(workflow)).values({f"{name}_stopped": True}))


def upgrade() -> None:
    for name in ENVIRONMENTS:
        op.add_column("workflows", sa.Column(f"{name}_stopped", sa.Boolean(), server_default=sa.false(), nullable=False))
    _stopped_by_hand()
    size, backups, by_time = _take_number("log.max_mb"), _take_number("log.backups"), _take_object("tasks.log_rotation.schedule")
    chosen = {} if backups is None else {"backups": backups}
    if by_time.get("on"):
        chosen |= {"unit": "days", "at": {"days": by_time.get("days", 2), "week": 7}.get(by_time.get("every"), 1)}
    elif size:
        chosen |= {"unit": "mb", "at": size}
    if chosen:
        _put(APP, chosen)
    kept, deleted = _take_number("api.log_retention_days"), _take_object("tasks.api_log.schedule").get("on", True)
    if not deleted:
        _put(API, {"at": None})
    elif kept is not None:
        days = min(365, max(1, kept // 2))
        _put(API, {"at": days, "unit": "days", "backups": max(0, round(kept / days) - 1)})
    for table, column, names in (("maintenance_tasks", "name", TASKS), ("notification_states", "key", [f"task:{one}" for one in TASKS])):
        one = sa.table(table, sa.column(column, sa.String))
        op.execute(one.delete().where(one.c[column].in_(names)))


def downgrade() -> None:
    for name in ENVIRONMENTS:  # in no batch: SQLite would make the table again, without its AUTOINCREMENT (0026)
        op.drop_column("workflows", f"{name}_stopped")
    app, api = _take_object(APP), {"at": 15, "unit": "days", "backups": 1, **_take_object(API)}
    if app.get("at") and app.get("unit") == "mb":
        _put("log.max_mb", str(app["at"]))
    if "backups" in app:
        _put("log.backups", str(min(50, app["backups"])))
    days = api["at"] * (api["backups"] + 1) if api["at"] and api["unit"] == "days" else 3650
    _put("api.log_retention_days", str(min(3650, days)))
    for key in (AUDIT, "tasks.log_rotation.schedule", *(f"{log}.{one}" for log in (API, AUDIT) for one in ("pending", "last"))):
        _take(key)
