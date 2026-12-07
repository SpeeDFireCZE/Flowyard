# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groups, members of projects through groups, API keys and the API request log in the
database: the rules the schema itself keeps (unique names and tokens, one user or one group
per membership, what goes with a deleted group, user or key) and the defaults of the API
settings."""
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, func, inspect, select
from sqlalchemy.exc import IntegrityError

from flowyard import instance_settings
from flowyard.models import (ALL_SCOPES, API_KEY_KINDS, API_KEY_OVERRIDES, API_SCOPES, ApiKey, ApiRequest, Group,
                             GroupMember, Project, ProjectMember, User)
from flowyard.text_keys import fold


def test_constants():
    assert API_KEY_KINDS == ("personal", "service")
    assert API_SCOPES == ("workflows:read", "executions:read", "insights:read", "projects:read", "users:read",
                          "credentials:read")
    assert ALL_SCOPES == "*"
    assert API_KEY_OVERRIDES == ("allow", "deny")


def _user(session, email="ann@example.com", name="Ann") -> User:
    user = User(email=email, name=name)
    session.add(user)
    session.flush()
    return user


def _group(session, name="Support", **values) -> Group:
    group = Group(name=name, name_key=fold(name), **values)
    session.add(group)
    session.flush()
    return group


def _team(session, name="Marketing") -> Project:
    project = Project(kind="team", name=name, name_key=fold(name), color="#7db2ff")
    session.add(project)
    session.flush()
    return project


def _key(session, *, kind="personal", user=None, token_hash="a" * 64, name="Backups", scopes=None) -> ApiKey:
    key = ApiKey(kind=kind, user_id=user.id if user is not None else None, name=name, token_hash=token_hash,
                 preview="abc123", scopes=scopes if scopes is not None else [ALL_SCOPES])
    session.add(key)
    session.flush()
    return key


def _count(database, model) -> int:
    with database.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_new_group_defaults(database):
    with database.session() as session:
        group = _group(session)
    with database.session() as session:
        stored = session.get(Group, group.id)
        assert (stored.name, stored.name_key, stored.description, stored.may_have_api_keys) == \
            ("Support", "support", "", False)
        assert stored.created_at.tzinfo is not None and stored.updated_at.tzinfo is not None


def test_group_name_unique_regardless_of_case(database):
    with database.session() as session:
        _group(session, "Účetní")
    for name in ("účetní", "UCETNI ", "Ucetni"):
        with pytest.raises(IntegrityError):
            with database.session() as session:
                _group(session, name)
    assert _count(database, Group) == 1


def test_user_once_per_group(database):
    with database.session() as session:
        ann, group = _user(session), _group(session)
        session.add(GroupMember(group_id=group.id, user_id=ann.id))
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(GroupMember(group_id=group.id, user_id=ann.id))
    assert _count(database, GroupMember) == 1


def test_project_member_is_a_user_or_a_group_never_both_or_neither(database):
    with database.session() as session:
        ann, group, project = _user(session), _group(session), _team(session)
        session.add_all([ProjectMember(project_id=project.id, user_id=ann.id, role="owner"),
                         ProjectMember(project_id=project.id, group_id=group.id, role="editor")])
    for principal in ({}, {"user_id": ann.id, "group_id": group.id}):
        with pytest.raises(IntegrityError):
            with database.session() as session:
                session.add(ProjectMember(project_id=_team(session, "Billing").id, role="viewer", **principal))
    with database.session() as session:
        members = session.scalars(select(ProjectMember).order_by(ProjectMember.id)).all()
        assert [(m.project_id, m.user_id, m.group_id, m.role) for m in members] == \
            [(project.id, ann.id, None, "owner"), (project.id, None, group.id, "editor")]
        assert members[0].id != members[1].id  # every membership has its own id


def test_group_once_per_project(database):
    with database.session() as session:
        group, other, project = _group(session), _group(session, "Sales"), _team(session)
        billing = _team(session, "Billing")
        session.add_all([ProjectMember(project_id=project.id, group_id=group.id, role="editor"),
                         ProjectMember(project_id=project.id, group_id=other.id, role="viewer"),
                         ProjectMember(project_id=billing.id, group_id=group.id, role="viewer")])
    with pytest.raises(IntegrityError):
        with database.session() as session:
            session.add(ProjectMember(project_id=project.id, group_id=group.id, role="owner"))
    assert _count(database, ProjectMember) == 3


def test_deleting_a_group_deletes_its_members_and_its_memberships_in_projects(database):
    with database.session() as session:
        ann, bob = _user(session), _user(session, "bob@example.com", "Bob")
        support, sales, project = _group(session), _group(session, "Sales"), _team(session)
        session.add_all([GroupMember(group_id=support.id, user_id=ann.id),
                         GroupMember(group_id=sales.id, user_id=bob.id),
                         ProjectMember(project_id=project.id, group_id=support.id, role="editor"),
                         ProjectMember(project_id=project.id, group_id=sales.id, role="viewer"),
                         ProjectMember(project_id=project.id, user_id=ann.id, role="owner")])
    with database.session() as session:
        session.execute(delete(Group).where(Group.id == support.id))
    with database.session() as session:
        assert [(m.group_id, m.user_id) for m in session.scalars(select(GroupMember))] == [(sales.id, bob.id)]
        assert sorted((m.user_id or 0, m.group_id or 0) for m in session.scalars(select(ProjectMember))) == \
            [(0, sales.id), (ann.id, 0)]
    assert (_count(database, User), _count(database, Project)) == (2, 1)


def test_deleting_a_user_takes_them_out_of_their_groups(database):
    with database.session() as session:
        ann, bob, group = _user(session), _user(session, "bob@example.com", "Bob"), _group(session)
        session.add_all([GroupMember(group_id=group.id, user_id=ann.id), GroupMember(group_id=group.id, user_id=bob.id)])
    with database.session() as session:
        session.execute(delete(User).where(User.id == ann.id))
    with database.session() as session:
        assert [m.user_id for m in session.scalars(select(GroupMember))] == [bob.id]
        assert _count(database, Group) == 1


def test_user_api_keys_override(database):
    with database.session() as session:
        ann, bob = _user(session), _user(session, "bob@example.com", "Bob")
        assert ann.api_keys_override is None  # follow the groups
        bob.api_keys_override = "deny"
    with database.session() as session:
        assert (session.get(User, ann.id).api_keys_override, session.get(User, bob.id).api_keys_override) == \
            (None, "deny")


def test_new_api_key_defaults(database):
    with database.session() as session:
        ann = _user(session)
        key = _key(session, user=ann, scopes=[])
        key.created_by = ann.id
    with database.session() as session:
        stored = session.get(ApiKey, key.id)
        assert (stored.kind, stored.user_id, stored.created_by, stored.name, stored.preview, stored.scopes) == \
            ("personal", ann.id, ann.id, "Backups", "abc123", [])
        assert stored.disabled_at is None and stored.last_used_at is None
        assert stored.created_at.tzinfo is not None


def test_api_key_scopes_are_a_list(database):
    with database.session() as session:
        everything = _key(session, kind="service", token_hash="a" * 64)
        some = _key(session, kind="service", token_hash="b" * 64, scopes=["workflows:read", "projects:read"])
    with database.session() as session:
        assert session.get(ApiKey, everything.id).scopes == ["*"]
        assert session.get(ApiKey, some.id).scopes == ["workflows:read", "projects:read"]


def test_api_key_token_hash_unique(database):
    with database.session() as session:
        _key(session, kind="service", token_hash="c" * 64)
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _key(session, kind="service", token_hash="c" * 64, name="Another")
    assert _count(database, ApiKey) == 1


@pytest.mark.parametrize(("kind", "with_owner"), [("personal", False), ("service", True), ("Personal", True),
                                                   ("root", False)])
def test_api_key_kind_and_owner_go_together(database, kind, with_owner):
    """A personal key has an owner and a service key has none (it belongs to the instance):
    the cascades below depend on it."""
    with pytest.raises(IntegrityError):
        with database.session() as session:
            _key(session, kind=kind, user=_user(session) if with_owner else None)
    assert _count(database, ApiKey) == 0


def test_deleting_a_user_deletes_their_own_keys_but_not_the_service_keys_they_created(database):
    with database.session() as session:
        ann, bob = _user(session), _user(session, "bob@example.com", "Bob")
        _key(session, user=ann, token_hash="a" * 64)
        _key(session, user=ann, token_hash="b" * 64, name="Laptop")
        kept = _key(session, user=bob, token_hash="c" * 64)
        service = _key(session, kind="service", token_hash="d" * 64, name="Monitoring")
        service.created_by = ann.id
    with database.session() as session:
        session.execute(delete(User).where(User.id == ann.id))
    with database.session() as session:
        assert sorted((k.id, k.kind, k.user_id, k.created_by) for k in session.scalars(select(ApiKey))) == \
            [(kept.id, "personal", bob.id, None), (service.id, "service", None, None)]


def _request(session, key, **values) -> ApiRequest:
    request = ApiRequest(**{"key_id": key.id, "key_name": key.name, "owner_id": key.user_id, "method": "GET",
                            "path": "/api/v1/workflows", "status": 200, "client_ip": "10.0.0.2", "duration_ms": 12,
                            **values})
    session.add(request)
    session.flush()
    return request


def test_api_requests_outlive_their_key_and_its_owner(database):
    """Revoking a key deletes it; its requests stay in the log with the key's name."""
    with database.session() as session:
        ann = _user(session)
        own, service = _key(session, user=ann), _key(session, kind="service", token_hash="b" * 64, name="Monitoring")
        first, second = _request(session, own), _request(session, service, status=403)
    with database.session() as session:
        assert session.get(ApiRequest, first.id).at.tzinfo is not None
        session.execute(delete(ApiKey).where(ApiKey.id == service.id))
    with database.session() as session:
        assert (session.get(ApiRequest, second.id).key_id, session.get(ApiRequest, second.id).key_name) == \
            (None, "Monitoring")
        session.execute(delete(User).where(User.id == ann.id))  # and with them their own keys
    with database.session() as session:
        rows = sorted((r.id, r.key_id, r.key_name, r.owner_id, r.method, r.path, r.status, r.client_ip, r.duration_ms)
                      for r in session.scalars(select(ApiRequest)))
    assert rows == [(first.id, None, "Backups", None, "GET", "/api/v1/workflows", 200, "10.0.0.2", 12),
                    (second.id, None, "Monitoring", None, "GET", "/api/v1/workflows", 403, "10.0.0.2", 12)]


def test_api_requests_indexes(database):
    """The log is read newest first, of all keys or of one key, and pruned by age; deleting a user
    finds that user's rows (owner_id SET NULL) without reading the whole log."""
    indexes = {index["name"]: (index["column_names"], bool(index["unique"]))
               for index in inspect(database.engine).get_indexes("api_requests")}
    assert indexes == {"ix_api_requests_at": (["at"], False), "ix_api_requests_key_id_at": (["key_id", "at"], False),
                       "ix_api_requests_owner_id": (["owner_id"], False)}


def test_api_settings_defaults(database):
    with database.session() as session:
        assert instance_settings.api_own_key_limit(session) == 5
        assert instance_settings.api_log_retention_days(session) == 30
        instance_settings.set(session, instance_settings.API_OWN_KEY_LIMIT_KEY, "0")
        instance_settings.set(session, instance_settings.API_LOG_RETENTION_DAYS_KEY, "90")
    with database.session() as session:
        assert (instance_settings.api_own_key_limit(session), instance_settings.api_log_retention_days(session)) == \
            (0, 90)
    assert (instance_settings.API_OWN_KEY_LIMIT_KEY, instance_settings.API_LOG_RETENTION_DAYS_KEY) == \
        ("api.own_key_limit", "api.log_retention_days")


@pytest.mark.parametrize("stored", ["", "five", "-1", "2.5", " ", " 7", "²", "\u0665"])  # superscript, Arabic-Indic
def test_api_settings_that_are_not_a_count_read_as_the_default(database, stored):
    with database.session() as session:
        instance_settings.set(session, instance_settings.API_OWN_KEY_LIMIT_KEY, stored)
        instance_settings.set(session, instance_settings.API_LOG_RETENTION_DAYS_KEY, stored)
    with database.session() as session:
        assert (instance_settings.api_own_key_limit(session), instance_settings.api_log_retention_days(session)) == \
            (5, 30)


def test_timestamps_are_aware(database):
    with database.session() as session:
        key = _key(session, kind="service")
        key.disabled_at = key.last_used_at = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
    with database.session() as session:
        stored = session.get(ApiKey, key.id)
        assert stored.disabled_at == stored.last_used_at == datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
