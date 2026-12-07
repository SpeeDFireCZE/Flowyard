# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit events: same transaction as the change, never secrets."""
import pytest
from sqlalchemy import select

from flowyard import audit
from flowyard.models import AuditEvent, User


def test_record_writes_event_with_actor(database):
    with database.session() as session:
        user = User(email="ann@example.com", name="Ann")
        session.add(user)
        session.flush()
        audit.record(session, "user.created", actor=user, target_type="user", target_id=user.id,
                     details={"role": "member"}, ip="10.0.0.1", request_id="r1")
    with database.session() as session:
        event = session.scalar(select(AuditEvent))
    assert (event.action, event.actor_email, event.target_id, event.details, event.ip) == \
        ("user.created", "ann@example.com", str(event.actor_id), {"role": "member"}, "10.0.0.1")


def test_record_without_actor_keeps_email_snapshot(database):
    with database.session() as session:
        audit.record(session, "user.login_failed", actor_email="nobody@example.com")
    with database.session() as session:
        event = session.scalar(select(AuditEvent))
    assert (event.actor_id, event.actor_email) == (None, "nobody@example.com")


def test_record_is_part_of_the_callers_transaction(database):
    with pytest.raises(RuntimeError):
        with database.session() as session:
            audit.record(session, "something.happened")
            session.flush()
            raise RuntimeError("the change failed")
    with database.session() as session:
        assert session.scalar(select(AuditEvent)) is None


@pytest.mark.parametrize("details", [
    {"password": "x"}, {"new_Password": "x"}, {"nested": {"api_token": "x"}}, {"list": [{"Cookie": "x"}]},
    {"client_secret": "x"}, {"Authorization": "x"}, {"api_key": "x"},
])
def test_secret_like_detail_keys_rejected(database, details):
    with database.session() as session:
        with pytest.raises(ValueError):
            audit.record(session, "x.y", details=details)


def test_long_ip_is_cut_to_the_column(database):
    with database.session() as session:
        audit.record(session, "x.y", ip="1" * 200)
    with database.session() as session:
        assert len(session.scalar(select(AuditEvent.ip))) == 64
