# SPDX-License-Identifier: AGPL-3.0-or-later
"""The application log: the file under the data folder, its rotation, reading its end and hiding
secrets on the way out (flowyard/applog.py)."""
from __future__ import annotations

import logging
import os
import stat
import time

import pytest

from flowyard import applog, instance_settings
from flowyard.secret_box import SecretBox


@pytest.fixture
def log_file(settings):
    path = applog.setup(settings)
    yield path
    applog.shutdown()


def _flush() -> None:
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_the_file_is_in_the_data_folder_and_private(settings, log_file):
    assert log_file == settings.data_dir / "logs" / "flowyard.log"
    logging.getLogger("flowyard.test").info("started for the test")
    _flush()
    assert "INFO    flowyard.test: started for the test" in log_file.read_text(encoding="utf-8")
    assert stat.S_IMODE(os.stat(log_file).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(log_file.parent).st_mode) == 0o700


def test_the_server_errors_go_in_but_not_the_access_lines(log_file):
    applog.attach_server_logs()
    logging.getLogger("uvicorn.error").error("the port is taken")
    logging.getLogger("uvicorn.access").info('127.0.0.1 - "GET /settings?key=fy_secret HTTP/1.1" 200')
    _flush()
    text = log_file.read_text(encoding="utf-8")
    assert "the port is taken" in text
    assert "GET /settings" not in text


def test_http_clients_stay_quiet(log_file):
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).level == logging.WARNING


def test_setup_twice_keeps_one_handler(settings, log_file):
    assert applog.setup(settings) == log_file
    own = [h for h in logging.getLogger().handlers if getattr(h, "baseFilename", None) == str(log_file)]
    assert len(own) == 1


def test_a_folder_that_cannot_be_written_is_no_reason_to_fail(settings, tmp_path, capsys):
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the folder should be")
    import dataclasses
    assert applog.setup(dataclasses.replace(settings, data_dir=blocked)) is None
    assert "log file" in capsys.readouterr().err


def test_the_end_of_a_long_file_without_the_torn_first_line(tmp_path):
    path = tmp_path / "big.log"
    path.write_text("".join(f"2026-11-27 10:00:00,000 INFO    flowyard: line {n}\n" for n in range(50_000)))
    lines = applog.read_lines(path, limit=100, level=None, secrets=[])
    assert len(lines) == 100
    assert lines[0].text.endswith("line 49900")
    assert lines[-1].text.endswith("line 49999")
    assert lines[-1].level == "INFO"


def test_the_level_filter(tmp_path):
    path = tmp_path / "mixed.log"
    path.write_text("2026-11-27 10:00:00,000 INFO    flowyard: fine\n"
                    "2026-11-27 10:00:01,000 ERROR   flowyard: broken\n"
                    "2026-11-27 10:00:02,000 WARNING flowyard: odd\n")
    assert [line.text[-6:] for line in applog.read_lines(path, limit=200, level="ERROR", secrets=[])] == ["broken"]
    assert len(applog.read_lines(path, limit=200, level=None, secrets=[])) == 3


@pytest.mark.parametrize(("line", "hidden"), [
    ("ldap bind failed with password=Tajne123 for cn=admin", "Tajne123"),
    ("client_secret: s3cr3t-value from the provider", "s3cr3t-value"),
    ('token exchange sent "Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.abc"', "eyJhbGciOiJSUzI1NiJ9.abc"),
    ("a request with fy_Q2x1Y2tlcnNBcmVHcmVhdDEyMzQ1Njc4OTA in it", "Q2x1Y2tlcnNBcmVHcmVhdDEyMzQ1Njc4OTA"),
    ("cannot connect to postgresql://flowyard:heslo99@postgres/flowyard", "heslo99"),
    ("api_key=abcdef12345 refused", "abcdef12345"),
])
def test_patterns_hide_what_looks_like_a_secret(line, hidden):
    masked = applog.mask(line, [])
    assert hidden not in masked
    assert "***" in masked


def test_an_at_sign_without_a_password_stays():
    assert applog.mask("mail sent to someone@example.org via smtp://mail.example.org", []) == \
        "mail sent to someone@example.org via smtp://mail.example.org"


def test_a_key_preview_stays_visible():
    assert applog.mask("key fy_Ab3dE9 disabled", []) == "key fy_Ab3dE9 disabled"


def test_known_secrets_are_replaced_anywhere():
    assert applog.mask("the directory said: wrong credentials (Kv9#tajne) for bind", ["Kv9#tajne"]) == \
        "the directory said: wrong credentials (***) for bind"


def test_a_long_line_does_not_hang_the_page():
    line = "x://a:" * 14_000 + "end"
    started = time.perf_counter()
    applog.mask(line, ["some-secret"])
    assert time.perf_counter() - started < 0.5


def test_known_secrets_without_a_database_still_cover_the_environment(settings):
    found = applog.known_secrets(None, settings, None)
    assert settings.secret_key in found
    assert settings.encryption_key in found


def test_known_secrets_include_the_stored_ones(settings, database):
    box = SecretBox([settings.encryption_key])
    with database.session() as db:
        instance_settings.set_secret(db, "ldap.bind_password", "Directory-Pass-1", box)
        db.commit()
        assert "Directory-Pass-1" in applog.known_secrets(db, settings, box)


def test_known_secrets_survive_a_broken_database(settings):
    class Broken:
        def execute(self, *args, **kwargs):
            raise RuntimeError("the database is down")

        scalars = execute
        get = execute

    found = applog.known_secrets(Broken(), settings, SecretBox([settings.encryption_key]))
    assert settings.secret_key in found


def test_the_download_is_masked(tmp_path):
    path = tmp_path / "flowyard.log"
    path.write_text("2026-11-27 10:00:00,000 ERROR   flowyard: password=Hidden1 and Known-Secret\n")
    body = b"".join(applog.masked_chunks(path, ["Known-Secret"])).decode()
    assert "Hidden1" not in body and "Known-Secret" not in body
    assert body.count("***") == 2


def test_rotation_follows_the_settings(log_file):
    applog.apply_rotation(max_mb=3, backups=7)
    handler = applog.current_handler()
    assert handler.maxBytes == 3 * 1024 * 1024
    assert handler.backupCount == 7


def test_rotation_settings_have_defaults_and_ranges(client, owner):
    owner, _password = owner
    with client.app.state.database.session() as db:
        owner = db.merge(owner)
        assert instance_settings.log_max_mb(db) == 10
        assert instance_settings.log_backups(db) == 5
        assert instance_settings.set_log_rotation(db, 20, 3, actor=owner, ip=None) is True
        assert instance_settings.set_log_rotation(db, 20, 3, actor=owner, ip=None) is False
        for bad in ((0, 3), (101, 3), (20, -1), (20, 51)):
            with pytest.raises(ValueError):
                instance_settings.set_log_rotation(db, *bad, actor=owner, ip=None)
        assert (instance_settings.log_max_mb(db), instance_settings.log_backups(db)) == (20, 3)


def test_files_and_backups_are_listed_by_name(settings, log_file):
    (log_file.parent / "flowyard.log.1").write_text("older\n")
    (log_file.parent / "other.log").write_text("x\n")
    assert [f.name for f in applog.available_files(settings)] == ["flowyard.log", "other.log"]
    assert [f.name for f in applog.backups(settings, "flowyard.log")] == ["flowyard.log.1"]


@pytest.mark.parametrize("name", ["../../env", "..\\..\\env", "/etc/passwd", "flowyard.log.x", "", "flowyard.log/..",
                                  ".log"])
def test_only_bare_names_inside_the_folder(settings, log_file, name):
    assert applog.safe_path(settings, name, with_backups=True) is None


def test_a_backup_only_where_backups_are_allowed(settings, log_file):
    (log_file.parent / "flowyard.log.2").write_text("older\n")
    assert applog.safe_path(settings, "flowyard.log.2", with_backups=False) is None
    assert applog.safe_path(settings, "flowyard.log.2", with_backups=True) == log_file.parent / "flowyard.log.2"
    assert applog.safe_path(settings, "flowyard.log", with_backups=False) == log_file


def test_the_app_writes_its_log_and_follows_the_stored_rotation(make_client, settings, database):
    with database.session() as db:
        instance_settings.set(db, instance_settings.LOG_MAX_MB_KEY, "4")
        instance_settings.set(db, instance_settings.LOG_BACKUPS_KEY, "2")
        db.commit()
    try:
        make_client()  # the test client runs the start-up too
        handler = applog.current_handler()
        assert handler.baseFilename == str(settings.data_dir / "logs" / "flowyard.log")
        assert (handler.maxBytes, handler.backupCount) == (4 * 1024 * 1024, 2)
        assert handler in logging.getLogger("uvicorn.error").handlers
    finally:
        applog.shutdown()


# --- after the final review ----------------------------------------------------------------------

@pytest.mark.parametrize(("line", "hidden"), [
    ('the provider answered {"access_token": "eyJhbGciOi.payload.sig", "token_type": "Bearer"}', "eyJhbGciOi.payload.sig"),
    ("settings were {'password': 'Dict-Pass-9', 'user': 'x'}", "Dict-Pass-9"),
    ('posted {"client_secret": "Json-Secret-3"}', "Json-Secret-3"),
    ("sent Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
    ("refresh_token=r3fr3sh-value&scope=openid", "r3fr3sh-value"),
])
def test_quoted_keys_and_basic_credentials_are_hidden(line, hidden):
    assert hidden not in applog.mask(line, [])


def test_a_long_run_of_word_characters_does_not_hang_the_mask():
    started = time.perf_counter()
    applog.mask("a" * 80_000 + "token", [])
    applog.mask("_" * 80_000 + "secret=x", [])
    assert time.perf_counter() - started < 0.5


def test_no_older_logs_still_keeps_the_file_small(log_file):
    applog.apply_rotation(max_mb=1, backups=0)
    handler = applog.current_handler()
    handler.maxBytes = 2000
    logger = logging.getLogger("flowyard.test")
    for number in range(200):
        logger.info("line number %s with some words to fill it", number)
    _flush()
    assert log_file.stat().st_size <= 2200
    assert not list(log_file.parent.glob("flowyard.log.*"))


def test_fewer_older_logs_delete_the_rest(log_file):
    for number in range(1, 6):
        (log_file.parent / f"flowyard.log.{number}").write_text(f"old {number}\n")
    applog.apply_rotation(max_mb=10, backups=2)
    assert sorted(path.name for path in log_file.parent.glob("flowyard.log.*")) == ["flowyard.log.1", "flowyard.log.2"]


def test_warnings_still_reach_the_console(log_file, capsys):
    logging.getLogger("flowyard.test").warning("the console still hears this")
    logging.getLogger("flowyard.test").info("but not this")
    err = capsys.readouterr().err
    assert "the console still hears this" in err and "but not this" not in err


def test_a_huge_line_does_not_slow_the_page(tmp_path):
    path = tmp_path / "huge.log"
    with path.open("w") as file:
        file.write("2026-11-27 10:00:00,000 INFO    flowyard: " + "x" * 6_000_000 + "\n")
        file.writelines(f"2026-11-27 10:00:01,000 INFO    flowyard: line {n}\n" for n in range(50))
    started = time.perf_counter()
    lines = applog.read_lines(path, limit=200, level=None, secrets=[])
    assert time.perf_counter() - started < 1.0
    assert lines[-1].text.endswith("line 49") and len(lines) >= 50


def test_the_level_is_read_at_its_place_and_a_traceback_stays_with_its_error(tmp_path):
    path = tmp_path / "mixed.log"
    path.write_text("2026-11-27 10:00:00,000 INFO    flowyard: the word ERROR in a message\n"
                    "2026-11-27 10:00:01,000 ERROR   flowyard.web: something broke\n"
                    "Traceback (most recent call last):\n"
                    '  File "x.py", line 1, in <module>\n'
                    "ValueError: no\n"
                    "2026-11-27 10:00:02,000 INFO    flowyard: fine again\n")
    all_lines = applog.read_lines(path, limit=200, level=None, secrets=[])
    assert all_lines[0].level == "INFO"
    errors_only = [line.text for line in applog.read_lines(path, limit=200, level="ERROR", secrets=[])]
    assert errors_only == ["2026-11-27 10:00:01,000 ERROR   flowyard.web: something broke",
                           "Traceback (most recent call last):", '  File "x.py", line 1, in <module>', "ValueError: no"]


def test_one_secret_that_cannot_be_read_leaves_the_others(settings, database):
    from flowyard.models.settings import Setting

    box = SecretBox([settings.encryption_key])
    other = SecretBox([SecretBox.generate_key() if hasattr(SecretBox, "generate_key") else
                       __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode()])
    with database.session() as db:
        db.add(Setting(key="aaa.broken", value=other.encrypt("Not-Mine-1"), is_secret=True))
        instance_settings.set_secret(db, "ldap.bind_password", "Directory-Pass-2", box)
        db.commit()
        found = applog.known_secrets(db, settings, box)
        assert "Directory-Pass-2" in found
        assert instance_settings.log_max_mb(db) == 10  # the session still works afterwards


def test_the_access_log_never_says_a_query_string():  # review of plans 69-73, I4: a webhook's ?token=
    """uvicorn's access lines go to the console (docker logs): an address's query, where a Jira webhook's token is,
    is left out of them."""
    import logging

    applog.attach_server_logs()
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', (
        "10.0.0.1:5000", "POST", "/webhook/jira-acme?token=fy_wh_secret-of-the-step", "1.1", 202), None)
    for one in logging.getLogger("uvicorn.access").filters:
        one.filter(record)
    assert record.getMessage() == '10.0.0.1:5000 - "POST /webhook/jira-acme HTTP/1.1" 202'
