# SPDX-License-Identifier: AGPL-3.0-or-later
"""The application log: the file under the data folder, its rotation, reading its end and hiding
secrets on the way out (flowyard/applog.py)."""
from __future__ import annotations

import logging
import os
import stat
import threading
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from flowyard import applog, instance_settings, log_rotation
from flowyard.secret_box import SecretBox
from tests._speed import slower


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


def test_a_line_no_file_can_hold_is_written_with_the_sign_for_it(log_file):
    logging.getLogger("flowyard.runs").warning("the file %s of %s is gone", os.fsdecode(b"r\xe9sum\xe9.pdf"), "\ud83d")
    _flush()
    assert "the file r�sum�.pdf of � is gone" in log_file.read_text(encoding="utf-8")


def test_the_clients_of_services_stay_quiet(log_file):
    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).level == logging.WARNING
    # a traceback of each server that hung up: the step says it in a sentence (audit of 24. 12. 2026)
    logging.getLogger("paramiko.transport").error("Exception (client): Error reading SSH protocol banner")
    logging.getLogger("smbprotocol.connection").error("the socket was closed")
    _flush()
    assert "banner" not in log_file.read_text(encoding="utf-8") and "socket" not in log_file.read_text(encoding="utf-8")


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
    ('token exchange sent "Authorization: Bearer ' + 'eyJhbGciOiJSUzI1NiJ9.abc"', "eyJhbGciOiJSUzI1NiJ9.abc"),
    ("a request with fy_Q2x1Y2tlcnNBcmVHcmVhdDEyMzQ1Njc4OTA in it", "Q2x1Y2tlcnNBcmVHcmVhdDEyMzQ1Njc4OTA"),
    ("cannot connect to postgresql://flowyard:heslo99@postgres/flowyard", "heslo99"),
    ("api_key=abcdef12345 refused", "abcdef12345"),
])
def test_patterns_hide_what_looks_like_a_secret(line, hidden):
    masked = applog.masker([])(line)
    assert hidden not in masked
    assert "***" in masked


def test_an_at_sign_without_a_password_stays():
    assert applog.masker([])("mail sent to someone@example.org via smtp://mail.example.org") == \
        "mail sent to someone@example.org via smtp://mail.example.org"


def test_a_key_preview_stays_visible():
    assert applog.masker([])("key fy_Ab3dE9 disabled") == "key fy_Ab3dE9 disabled"


def test_known_secrets_are_replaced_anywhere():
    assert applog.masker(["Kv9#tajne"])("the directory said: wrong credentials (Kv9#tajne) for bind") == \
        "the directory said: wrong credentials (***) for bind"


def test_a_long_line_does_not_hang_the_page():
    line = "x://a:" * 14_000 + "end"
    started = time.thread_time()
    applog.masker(["some-secret"])(line)
    assert time.thread_time() - started < 0.5 * slower()


def test_known_secrets_without_a_database_still_cover_the_environment(settings):
    found = applog.known_secrets(None, settings, None)
    assert settings.secret_key in found
    assert settings.encryption_key in found


def test_known_secrets_include_the_stored_ones(settings, database):
    box = SecretBox(settings.encryption_key)
    with database.session() as db:
        instance_settings.set_secret(db, "ldap.bind_password", "Directory-Pass-1", box)
        db.commit()
        assert "Directory-Pass-1" in applog.known_secrets(db, settings, box)


def test_known_secrets_are_those_of_vaults_webhooks_and_oauth_too(settings, database):
    import json

    from flowyard.credentials import oauth2
    from flowyard.models import Credential, JiraWebhook, OAuthToken, SecretStore, WebhookToken
    from tests._world import build

    _people, ids = build(database)
    box = SecretBox(settings.encryption_key)
    with database.session() as db:
        db.add(SecretStore(name="Vault", kind="vault", settings={},
                           secret=box.encrypt(json.dumps({"token": "vault-Sign-In", "role": "not-hidden"}))))
        db.add(WebhookToken(workflow_id=ids["Invoices"], node_id="w", environment="uat",
                            token_encrypted=box.encrypt("fy_wh_1234567")))
        db.add(JiraWebhook(workflow_id=ids["Invoices"], node_id="j", environment="uat", state="registered",
                           fingerprint="f", signing_secret=box.encrypt("jira-Signing")))
        credential = Credential(project_id=ids["finance"], name="O", name_key="o", type="oauth2",
                                production_values=box.encrypt(json.dumps({"client_id": "seen", "client_secret": "4711"})))
        db.add(credential)
        db.flush()
        db.add(OAuthToken(credential_id=credential.id, environment="uat", refresh_token=box.encrypt("refresh-Me"),
                          access_token=oauth2.sealed(box, "access-Me", {})))
        db.flush()
        found = set(applog.known_secrets(db, settings, box))
    assert {"vault-Sign-In", "fy_wh_1234567", "jira-Signing", "refresh-Me", "access-Me", "4711"} <= found
    assert not {"not-hidden", "seen"} & found


def test_known_secrets_survive_a_broken_database(settings):
    class Broken:
        def execute(self, *args, **kwargs):
            raise RuntimeError("the database is down")

        scalars = execute
        get = execute

    found = applog.known_secrets(Broken(), settings, SecretBox(settings.encryption_key))
    assert settings.secret_key in found


def test_the_download_is_masked(tmp_path):
    path = tmp_path / "flowyard.log"
    path.write_text("2026-11-27 10:00:00,000 ERROR   flowyard: password=Hidden1 and Known-Secret\n")
    body = b"".join(applog.masked_chunks(path, ["Known-Secret"])).decode()
    assert "Hidden1" not in body and "Known-Secret" not in body
    assert body.count("***") == 2


def test_rotation_follows_the_settings(log_file):
    applog.apply_rotation(max_mb=3, backups=7)
    handler = applog._handler
    assert handler.maxBytes == 3 * 1024 * 1024
    assert handler.backupCount == 7


def say(day):
    """A line written on that day of December 2026, at noon."""
    record = logging.LogRecord("flowyard.test", logging.INFO, __file__, 1, "a line", None, None)
    record.created = datetime(2026, 12, day, 12).timestamp()
    applog._handler.handle(record)


def days_in(path):
    """The days of the lines of a log file."""
    return [int(line[8:10]) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_a_new_file_begins_after_so_many_days(settings, log_file):
    applog.apply_rotation(max_mb=10, backups=2, days=3)
    for day in (1, 1, 3):
        say(day)
    applog.shutdown()  # the days count from the first line in the file, not from the start of the server
    applog.setup(settings)
    applog.apply_rotation(max_mb=10, backups=2, days=3)
    for day in (3, 4, 6, 20, 21):
        say(day)
    older = [log_file.with_name(f"flowyard.log.{number}") for number in (1, 2, 3)]
    assert days_in(log_file) == [20, 21] and [days_in(path) for path in older] == [[4, 6], [1, 1, 3, 3], []]


def test_the_size_counts_too_and_without_days_only_that(log_file):
    applog.apply_rotation(max_mb=10, backups=2)
    say(1)
    say(28)
    assert days_in(log_file) == [1, 28]
    applog.apply_rotation(max_mb=10, backups=2, days=30)
    applog._handler.maxBytes = log_file.stat().st_size + 10
    say(29)
    assert days_in(log_file) == [29] and days_in(log_file.with_name("flowyard.log.1")) == [1, 28]


def test_with_no_older_logs_the_days_begin_the_file_anew(log_file):
    applog.apply_rotation(max_mb=10, backups=0, days=1)
    for day in (1, 1, 2):
        say(day)
    assert days_in(log_file) == [2] and not list(log_file.parent.glob("flowyard.log.*"))


def test_a_file_of_another_form_and_a_clock_set_back_rotate_nothing(log_file):
    log_file.write_text("no line of Flowyard's\n")
    applog.apply_rotation(max_mb=10, backups=2, days=1)
    say(5)
    say(1)
    assert len(log_file.read_text().splitlines()) == 3
    say(6)  # from the first line written since
    assert days_in(log_file) == [6]


def test_rotating_by_hand(log_file):
    applog.apply_rotation(max_mb=10, backups=2)
    assert not applog.rotate()  # nothing in it yet: an empty one would push the oldest out
    say(1)
    assert applog.rotate() and not applog.rotate()
    assert days_in(log_file.with_name("flowyard.log.1")) == [1] and days_in(log_file) == []
    applog.shutdown()
    assert not applog.rotate()


def test_a_file_deleted_by_hand_is_none_to_put_aside_and_is_there_again(log_file):
    log_file.with_name("flowyard.log.1").write_text("2026-12-01 an older one\n")
    say(2)
    log_file.unlink()
    say(3)  # goes to the file nobody finds any more
    assert not applog.rotate() and days_in(log_file.with_name("flowyard.log.1")) == [1]
    say(4)
    assert days_in(log_file) == [4]


def test_by_size_again_after_it_went_by_days(log_file):
    applog.apply_rotation(max_mb=10, backups=2, days=1)
    say(1)
    applog.apply_rotation(max_mb=10, backups=2)
    say(9)
    assert days_in(log_file) == [1, 9]


def test_a_rotation_by_hand_waits_for_a_line_that_is_being_written(log_file):
    say(1)
    applog._handler.acquire()
    done = []
    try:
        by_hand = threading.Thread(target=lambda: done.append(applog.rotate()))
        by_hand.start()
        by_hand.join(0.3)
        assert not done and days_in(log_file) == [1]
    finally:
        applog._handler.release()
    by_hand.join(20)
    assert done == [True] and days_in(log_file) == []


def test_a_start_deletes_no_older_log_before_it_knows_how_many_stay(settings, make_client, database, monkeypatch):
    """The first lines of a start come before the setting is read: with a file of 10 MB they rotated it, and of 20 older ones
    the 15 oldest were deleted."""
    folder = applog.log_dir(settings)
    folder.mkdir(parents=True)
    with open(folder / "flowyard.log", "wb") as file:
        file.write(b"2026-12-20 a long log\n")
        file.truncate(11 * 2**20)
    for number in range(1, 21):
        (folder / f"flowyard.log.{number}").write_text(f"{number}\n")

    def older():
        return sorted(int(path.suffix[1:]) for path in folder.glob("flowyard.log.*"))

    try:
        applog.setup(settings)
        logging.getLogger("flowyard.test").warning("cannot start yet")
        assert older() == list(range(1, 21)) and (folder / "flowyard.log.1").read_text() == "1\n"
        with monkeypatch.context() as away:  # nor when it cannot be read: by the usual size, but as many as there may be
            away.setattr(log_rotation, "load", lambda *_given: 1 / 0)
            make_client()
        assert older() == list(range(1, 22))
        assert applog._handler.maxBytes == 10 * 2**20
    finally:
        applog.shutdown()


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
        instance_settings.set(db, log_rotation.KEYS["app"], '{"at": 4, "unit": "mb", "backups": 2}')
        db.commit()
    try:
        make_client()  # the test client runs the start-up too
        handler = applog._handler
        assert handler.baseFilename == str(settings.data_dir / "logs" / "flowyard.log")
        assert (handler.maxBytes, handler.backupCount, handler.days) == (4 * 1024 * 1024, 2, None)
        assert handler in logging.getLogger("uvicorn.error").handlers
    finally:
        applog.shutdown()


# --- after the final review ----------------------------------------------------------------------

@pytest.mark.parametrize(("line", "hidden"), [
    ('the provider answered {"access_token": "eyJhbGciOi.payload.sig", "token_type": "Bearer"}', "eyJhbGciOi.payload.sig"),
    ("settings were {'password': 'Dict-Pass-9', 'user': 'x'}", "Dict-Pass-9"),
    ('posted {"client_secret": "Json-Secret-3"}', "Json-Secret-3"),
    ("sent Authorization: Basic " + "dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
    ("refresh_token=r3fr3sh-value&scope=openid", "r3fr3sh-value"),
])
def test_quoted_keys_and_basic_credentials_are_hidden(line, hidden):
    assert hidden not in applog.masker([])(line)


def test_a_long_run_of_word_characters_does_not_hang_the_mask():
    started = time.thread_time()
    applog.masker([])("a" * 80_000 + "token")
    applog.masker([])("_" * 80_000 + "secret=x")
    assert time.thread_time() - started < 0.5 * slower()


def test_no_older_logs_still_keeps_the_file_small(log_file):
    applog.apply_rotation(max_mb=1, backups=0)
    handler = applog._handler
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
    assert time.perf_counter() - started < 1.0 * slower()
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

    box = SecretBox(settings.encryption_key)
    other = SecretBox(SecretBox.generate_key() if hasattr(SecretBox, "generate_key") else
                       __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode())
    with database.session() as db:
        db.add(Setting(key="aaa.broken", value=other.encrypt("Not-Mine-1"), is_secret=True))
        instance_settings.set_secret(db, "ldap.bind_password", "Directory-Pass-2", box)
        db.commit()
        found = applog.known_secrets(db, settings, box)
        assert "Directory-Pass-2" in found
        assert log_rotation.load(db, "app").at == 10  # the session still works afterwards


@pytest.mark.parametrize(("path", "said"), [
    ("/webhook/jira-acme?token=fy_wh_secret-of-the-step", "/webhook/jira-acme"), ("/approval/the-key?x=1", "/approval/***"),
    ("/fill/the-key", "/fill/***"), ("/workflows/5", "/workflows/5")])
def test_the_access_log_never_says_a_query_string_nor_a_key(path, said):  # review of plans 69-73, I4: a webhook's ?token=
    """uvicorn's access lines go to the console (docker logs): an address's query, where a Jira webhook's token is, is left
    out of them, and what follows /approval/ or /fill/ too: whoever has it answers in the other's name."""
    applog.attach_server_logs()
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', (
        "10.0.0.1:5000", "POST", path, "1.1", 202), None)
    for one in logging.getLogger("uvicorn.access").filters:
        one.filter(record)
    assert record.getMessage() == f'10.0.0.1:5000 - "POST {said} HTTP/1.1" 202'


# --- lines that anybody who finds the server can cause (last review of the audit) --------------------------------------

def test_a_kind_of_line_is_said_ten_times_a_minute_and_the_others_are_counted():
    sparing = applog.Sparing()
    assert [sparing.more("a", now=5.0) for _ in range(12)] == [""] * 10 + [None] * 2
    assert sparing.more("b", now=5.0) == "" and sparing.more("a", now=64.0) is None
    assert sparing.more("a", now=65.0) == " (3 lines held back before)" and sparing.more("a", now=66.0) == ""


def test_a_stranger_pushes_nothing_out_of_the_log(client, caplog):
    """A thousand requests of another site with addresses of 60 KB were 60 MB: all the log keeps."""
    caplog.set_level(logging.INFO)
    for number in range(40):
        assert client.post(f"/{number}/" + "x" * 5000, headers={"Origin": "http://" + "y" * 5000 + ".example"}).status_code == 403
        assert client.get("/auth/oidc/77/callback").status_code == 401
    lines = [record.getMessage() for record in caplog.records]
    assert sum("it came from" in line for line in lines) == 10 and max(map(len, lines)) < 600
    assert sum("no sign-in of this browser" in line for line in lines) == 10


def test_the_key_of_a_link_is_in_no_line_of_the_log(client, caplog, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from flowyard.web import approval_pages, fill_pages

    client.post("/approval/key-of-an-approval", headers={"Origin": "http://elsewhere.example"})
    quiet = TestClient(client.app, raise_server_exceptions=False)
    for error in (OperationalError("SELECT", {}, Exception("database is locked")), RuntimeError("broken")):
        def breaks(*_given, error=error, **_more):
            raise error

        monkeypatch.setattr(approval_pages, "_guard", breaks)
        monkeypatch.setattr(fill_pages, "_guard", breaks)
        assert {quiet.get(address).status_code for address in ("/approval/key-of-an-approval", "/fill/key-of-a-form")} <= {500, 503}
    lines = [record.getMessage() for record in caplog.records if "/approval/" in record.getMessage() or "/fill/" in record.getMessage()]
    assert len(lines) == 5 and not [line for line in lines if "key-of" in line], lines
