# SPDX-License-Identifier: AGPL-3.0-or-later
"""Configuration from environment variables and generated key files."""
import os
import stat
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from flowyard.config import ConfigError, load_settings, redact_url

GOOD_SECRET = "s" * 40


def env_for(tmp_path, **extra):
    env = {"FLOWYARD_DATA_DIR": str(tmp_path / "data")}
    env.update(extra)
    return env


def test_defaults(tmp_path):
    settings = load_settings(env_for(tmp_path))
    assert settings.port == 8460
    assert settings.host == "127.0.0.1"
    assert settings.auto_migrate is True
    assert settings.session_max_age == timedelta(hours=168)
    assert settings.external_session_hours == 12
    assert settings.database_url == f"sqlite:///{tmp_path / 'data' / 'flowyard.db'}"
    assert settings.public_origin is None
    assert settings.trusted_proxies == ()
    assert settings.cookie_secure is None


def test_default_data_dir_is_in_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = load_settings({})
    assert settings.data_dir == tmp_path / ".flowyard"


def test_key_files_created_with_mode_600_and_reused(tmp_path):
    first = load_settings(env_for(tmp_path))
    second = load_settings(env_for(tmp_path))
    assert first.secret_key == second.secret_key
    assert first.encryption_key == second.encryption_key
    for name in ("secret_key", "encryption_key"):
        assert stat.S_IMODE(os.stat(tmp_path / "data" / name).st_mode) == 0o600
    Fernet(first.encryption_key.encode())  # a valid Fernet key


def test_env_keys_override_files(tmp_path):
    key = Fernet.generate_key().decode()
    settings = load_settings(env_for(tmp_path, FLOWYARD_SECRET_KEY=GOOD_SECRET, FLOWYARD_ENCRYPTION_KEY=key))
    assert settings.secret_key == GOOD_SECRET
    assert settings.encryption_key == key
    assert not (tmp_path / "data" / "secret_key").exists()


def test_short_secret_key_rejected(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_SECRET_KEY="short"))
    assert "FLOWYARD_SECRET_KEY" in str(err.value)


def test_short_secret_key_file_rejected(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "secret_key").write_text("short")
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path))
    assert "secret_key" in str(err.value)


def test_invalid_encryption_key_rejected(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_ENCRYPTION_KEY="not-a-fernet-key"))
    assert "FLOWYARD_ENCRYPTION_KEY" in str(err.value)


def test_public_url_with_path_rejected(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_PUBLIC_URL="https://flow.example.com/app"))
    assert "FLOWYARD_PUBLIC_URL" in str(err.value)


def test_public_url_normalized(tmp_path):
    settings = load_settings(env_for(tmp_path, FLOWYARD_PUBLIC_URL="HTTPS://Flow.Example.com:8443/"))
    assert settings.public_origin == "https://flow.example.com:8443"


@pytest.mark.parametrize(("public_url", "flag", "expected"), [
    ("https://flow.example.com", "", True),
    ("http://flow.example.com", "", None),   # None = decided per request by its scheme
    ("https://flow.example.com", "0", False),
    ("", "1", True),
    ("", "", None),
])
def test_cookie_secure_follows_https_public_url(tmp_path, public_url, flag, expected):
    settings = load_settings(env_for(tmp_path, FLOWYARD_PUBLIC_URL=public_url, FLOWYARD_COOKIE_SECURE=flag))
    assert settings.cookie_secure is expected


def test_trusted_proxies_parsed(tmp_path):
    settings = load_settings(env_for(tmp_path, FLOWYARD_TRUSTED_PROXIES="10.0.0.0/8, 192.168.1.1"))
    assert settings.trusted_proxies == ("10.0.0.0/8", "192.168.1.1")
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_TRUSTED_PROXIES="nonsense"))
    assert "FLOWYARD_TRUSTED_PROXIES" in str(err.value)


def test_port_and_session_age_and_auto_migrate(tmp_path):
    settings = load_settings(env_for(tmp_path, FLOWYARD_PORT="9001", FLOWYARD_SESSION_MAX_AGE_HOURS="12",
                                     FLOWYARD_AUTO_MIGRATE="0", FLOWYARD_HOST="0.0.0.0",
                                     FLOWYARD_EXTERNAL_SESSION_HOURS="168"))
    assert (settings.port, settings.host) == (9001, "0.0.0.0")
    assert settings.session_max_age == timedelta(hours=12)
    assert settings.external_session_hours == 168
    assert settings.auto_migrate is False


@pytest.mark.parametrize(("name", "value"), [
    ("FLOWYARD_PORT", "abc"), ("FLOWYARD_PORT", "70000"), ("FLOWYARD_SESSION_MAX_AGE_HOURS", "0"),
    ("FLOWYARD_EXTERNAL_SESSION_HOURS", "0"), ("FLOWYARD_EXTERNAL_SESSION_HOURS", "169"),
])
def test_bad_numbers_give_config_error(tmp_path, name, value):
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, **{name: value}))
    assert name in str(err.value)


def test_repr_hides_secrets(tmp_path):
    settings = load_settings(env_for(tmp_path, FLOWYARD_DATABASE_URL="postgresql://u:pw-secret@h/db"))
    text = repr(settings)
    assert settings.secret_key not in text
    assert settings.encryption_key not in text
    assert "pw-secret" not in text


def test_redact_url():
    assert redact_url("postgresql+psycopg://u:pw@h:5432/db") == "postgresql+psycopg://u:***@h:5432/db"
    assert redact_url("sqlite:///x.db") == "sqlite:///x.db"


@pytest.mark.parametrize(("url", "redacted"), [
    ("postgresql://u@h/db?password=pw-secret", "postgresql://u@h/db?password=***"),
    ("postgresql://u@h/db?sslmode=require&Password=pw-secret&application_name=fy",
     "postgresql://u@h/db?sslmode=require&Password=***&application_name=fy"),
    ("postgresql://u:pw-secret@h/db?PASSWORD=pw@secret", "postgresql://u:***@h/db?PASSWORD=***"),
    ("postgresql://u@h/db?sslmode=require&sslpassword=key-secret", "postgresql://u@h/db?sslmode=require&sslpassword=***"),
    ("postgresql://u@h/db?pass%77ord=pw-secret", "postgresql://u@h/db?pass%77ord=***"),
    ("postgresql://u@h/db?%50ASSWORD=pw-secret&x=1", "postgresql://u@h/db?%50ASSWORD=***&x=1"),
    ("postgresql://u@h/db?my_password=pw-secret&passwords=pw-secret",
     "postgresql://u@h/db?my_password=***&passwords=***"),
    ("postgresql://u@h/db?password=pw#secret", "postgresql://u@h/db?password=***"),
    ("postgresql://u@h/db?sslmode=require&passfile=/home/u/.pgpass&application_name=fy",
     "postgresql://u@h/db?sslmode=require&passfile=/home/u/.pgpass&application_name=fy"),
], ids=["only-parameter", "any-case-among-others", "both-places", "sslpassword", "percent-encoded-name",
        "percent-encoded-upper-case", "name-contains-password", "hash-in-the-value", "other-names"])
def test_redact_url_hides_a_password_query_parameter(url, redacted):
    """libpq takes the password from the query too (postgresql://u@h/db?password=...), and the
    client key's from sslpassword; SQLAlchemy decodes the names (pass%77ord is password)."""
    assert redact_url(url) == redacted
    parsed = make_url(url)  # what the driver gets, read by SQLAlchemy itself
    hidden = [parsed.password] + [value for name, values in parsed.query.items() if "password" in name.lower()
                                  for value in ((values,) if isinstance(values, str) else values)]
    assert not [value for value in hidden if value and value in redact_url(url)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_unwritable_data_dir_gives_config_error(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with pytest.raises(ConfigError) as err:
            load_settings({"FLOWYARD_DATA_DIR": str(locked / "data")})
        assert str(locked / "data") in str(err.value)
        assert "chown -R" in str(err.value)  # what to run, in Docker too (review of plan 27, I8)
    finally:
        locked.chmod(0o700)


def test_allowed_hosts_parsed(tmp_path):
    settings = load_settings(env_for(tmp_path, FLOWYARD_ALLOWED_HOSTS="NAS.home.arpa, flow.lan"))
    assert settings.allowed_hosts == ("nas.home.arpa", "flow.lan")
    assert load_settings(env_for(tmp_path)).allowed_hosts == ()
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_ALLOWED_HOSTS="https://flow.lan/"))
    assert "FLOWYARD_ALLOWED_HOSTS" in str(err.value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_unreadable_key_file_gives_config_error(tmp_path):
    (tmp_path / "data").mkdir()
    key_file = tmp_path / "data" / "secret_key"
    key_file.write_text("s" * 40)
    key_file.chmod(0o000)
    try:
        with pytest.raises(ConfigError) as err:
            load_settings(env_for(tmp_path))
        assert str(key_file) in str(err.value)
    finally:
        key_file.chmod(0o600)


def test_non_utf8_key_file_gives_config_error(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "secret_key").write_bytes(b"\xff\xfe" * 30)
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path))
    assert "secret_key" in str(err.value)


@pytest.mark.parametrize("url", ["mysql://u@h/db", "garbage", "sqlite+nonsense:///x"])
def test_unsupported_database_url_gives_config_error(tmp_path, url):
    with pytest.raises(ConfigError) as err:
        load_settings(env_for(tmp_path, FLOWYARD_DATABASE_URL=url))
    assert "FLOWYARD_DATABASE_URL" in str(err.value)


def test_data_dir_owned_by_someone_else_is_fine_when_writable(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", refuse)
    settings = load_settings(env_for(tmp_path))
    assert settings.data_dir == tmp_path / "data"


@pytest.mark.parametrize(("text", "yes"), [("1", True), ("true", True), ("Yes", True), ("on", True), ("0", False),
                                           ("false", False), ("no", False), (" OFF ", False)])
def test_a_yes_or_no_is_read_as_people_write_it(tmp_path, text, yes):
    """FLOWYARD_AUTO_MIGRATE=false migrated all the same, FLOWYARD_COOKIE_SECURE=true was passed over in silence."""
    found = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path), "FLOWYARD_AUTO_MIGRATE": text,
                           "FLOWYARD_COOKIE_SECURE": text, "FLOWYARD_DOCKER": text})
    assert (found.auto_migrate, found.cookie_secure, found.in_docker) == (yes, yes, yes)


@pytest.mark.parametrize("variable", ["FLOWYARD_AUTO_MIGRATE", "FLOWYARD_COOKIE_SECURE", "FLOWYARD_DOCKER"])
def test_what_is_neither_yes_nor_no_is_refused(tmp_path, variable):
    with pytest.raises(ConfigError, match=f"{variable} must be 1 or 0"):
        load_settings({"FLOWYARD_DATA_DIR": str(tmp_path), variable: "maybe"})


def test_the_keys_are_made_on_a_file_system_without_hard_links_too(tmp_path, monkeypatch):
    def refused(*_args):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "link", refused)
    first = load_settings({"FLOWYARD_DATA_DIR": str(tmp_path)})
    assert load_settings({"FLOWYARD_DATA_DIR": str(tmp_path)}).secret_key == first.secret_key
    assert (tmp_path / "encryption_key").read_text() == first.encryption_key
    assert (tmp_path / "secret_key").stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob(".secret_key.*"))  # nothing left of the way there
