# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page Flowyard shows instead of exiting when it cannot start (flowyard/outage.py)."""
import pytest
from markupsafe import escape
from sqlalchemy.exc import ProgrammingError
from starlette.testclient import TestClient

from flowyard import outage
from flowyard.config import ConfigError
from flowyard.db import DatabaseUnavailable, describe_database_error
from flowyard.dbmigrate import DatabaseTooNew, DatabaseTooOld, ForeignKeyViolation
from flowyard.instance_settings import EncryptionKeyChanged
from flowyard.web import SECURITY_HEADERS
from tests.test_no_inline_js import inline_problems

FOLDER = "/srv/flowyard/missing"
MISSING_FOLDER = DatabaseUnavailable("The folder {folder} of the SQLite database does not exist.",
                                     {"folder": FOLDER},
                                     advice_key="Create it, or set FLOWYARD_DATABASE_URL to another file.")
ENGLISH = f"The folder {FOLDER} of the SQLite database does not exist."
CZECH = f"Složka {FOLDER} pro databázi SQLite neexistuje."


def page(error: BaseException, path: str = "/", **headers: str):
    return TestClient(outage.outage_app(outage.problem_for(error))).get(path, headers=headers)


def test_every_address_answers_503_with_the_reason():
    client = TestClient(outage.outage_app(outage.problem_for(MISSING_FOLDER)))
    for method, path in (("GET", "/"), ("GET", "/login"), ("GET", "/settings/interface"), ("POST", "/login"),
                         ("GET", "/api/v1/me"), ("DELETE", "/api/v1/thing"), ("HEAD", "/setup")):
        response = client.request(method, path)
        assert response.status_code == 503, f"{method} {path}"
        if method != "HEAD":
            assert ENGLISH in response.text and "FLOWYARD_DATABASE_URL" in response.text, f"{method} {path}"


def test_page_follows_the_browser_language_with_english_below():
    czech = page(MISSING_FOLDER, **{"Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.5"}).text
    assert '<html lang="cs" data-theme="dark" data-backdrop="lively">' in czech  # public: the dark theme, lively
    assert CZECH in czech and ENGLISH in czech and czech.index(CZECH) < czech.index(ENGLISH)
    assert 'lang="en"' in czech  # the English original says which language it is in
    for english in (page(MISSING_FOLDER, **{"Accept-Language": "en"}).text, page(MISSING_FOLDER).text):
        assert '<html lang="en" data-theme="dark" data-backdrop="lively">' in english
        assert english.count(ENGLISH) == 1 and CZECH not in english


def test_healthz_reports_unavailable():
    response = page(MISSING_FOLDER, "/healthz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_values_are_escaped():
    error = DatabaseUnavailable("The folder {folder} of the SQLite database does not exist.",
                                {"folder": "/srv/<script>x</script>"})
    text = page(error).text
    assert "&lt;script&gt;x&lt;/script&gt;" in text and "<script>x</script>" not in text


def test_outage_page_has_the_security_headers_and_no_inline_code():
    client = TestClient(outage.outage_app(outage.problem_for(MISSING_FOLDER)))
    for path in ("/", "/healthz", "/static/css/app.css"):
        response = client.get(path)
        for name, value in SECURITY_HEADERS.items():
            assert response.headers.get(name) == value, f"{path}: {name}"
    assert client.get("/static/css/app.css").status_code == 200  # the page's own stylesheet is served
    response = client.get("/")
    assert response.headers["cache-control"] == "no-store"  # gone from the browser once Flowyard runs
    assert inline_problems(response.text) == []


def test_page_never_shows_the_database_url():
    """The page is open to anyone who reaches the server; the URL stays in the console and the log."""
    import psycopg

    url = "postgresql://flowyard_owner:pw-secret@db.example.com:5432/flowyard_production"
    error = describe_database_error(url, ProgrammingError("SELECT 1", None,
                                                          psycopg.errors.UndefinedTable("relation users is missing")))
    assert "db.example.com" in str(error)  # the console line keeps the (redacted) URL
    for language in ("en", "cs"):
        text = page(error, **{"Accept-Language": language}).text
        assert "relation users is missing" in text
        for part in ("db.example.com", "flowyard_owner", "flowyard_production", "pw-secret"):
            assert part not in text, f"{language}: {part}"


POSTGRES_URL = "postgresql://flowyard_owner:pw-secret@db.example.com:6543/flowyard_production"
NAMES = ("db.example.com", "6543", "flowyard_owner", "flowyard_production", "pw-secret")


def _connect_error(message: str):
    import psycopg
    from sqlalchemy.exc import OperationalError

    return OperationalError(None, None, psycopg.OperationalError(message))


@pytest.mark.parametrize(("error", "shown"), [
    (_connect_error('connection failed: connection to server at "db.example.com" (10.0.0.5), port 6543 failed: '
                    'Connection refused'), "Connection refused"),
    (_connect_error('connection failed: connection to server at "db.example.com" (10.0.0.5), port 6543 failed: '
                    'FATAL:  password authentication failed for user "flowyard_owner"'),
     'password authentication failed for user "..."'),
    (_connect_error('connection failed: connection to server at "db.example.com" (10.0.0.5), port 6543 failed: '
                    'FATAL:  database "flowyard_production" does not exist'), 'database "..." does not exist'),
    (_connect_error("failed to resolve host 'db.example.com': [Errno -2] Name or service not known"),
     "failed to resolve host '...': [Errno -2] Name or service not known"),
    (ProgrammingError("CREATE TABLE users", None, __import__("psycopg").errors.InsufficientPrivilege(
        "permission denied for database flowyard_production")), "permission denied for database ..."),
], ids=["refused", "wrong-password", "no-database", "unknown-host", "other-error-naming-the-database"])
def test_page_never_names_the_postgres_server_user_or_database(error, shown):
    """The console line keeps them (the URL redacted); the page, open to anyone, says what is
    wrong without them."""
    explained = describe_database_error(POSTGRES_URL, error)
    console = str(explained)
    assert "db.example.com" in console and "pw-secret" not in console
    for language in ("en", "cs"):
        text = page(explained, **{"Accept-Language": language}).text
        assert str(escape(shown)) in text, language
        for name in NAMES:
            assert name not in text, f"{language}: {name}"


def test_page_keeps_what_the_owner_acts_on():
    """The GRANT to run names the PostgreSQL user; the chown advice the folder and the user id."""
    import psycopg

    grant = describe_database_error(POSTGRES_URL, ProgrammingError("CREATE TABLE users", None,
                                                                    psycopg.errors.InsufficientPrivilege(
                                                                        "permission denied for schema public")))
    assert "GRANT CREATE ON SCHEMA public TO flowyard_owner;" in page(grant).text
    unwritable = DatabaseUnavailable("Flowyard runs as user {uid}:{gid} and cannot write to {path}.",
                                     {"uid": 1000, "gid": 1000, "path": "/srv/flowyard/flowyard.db"},
                                     advice_key="Give that user write access, for example: sudo chown -R {uid}:{gid} "
                                                "{folder}", advice_values={"uid": 1000, "gid": 1000, "folder": "/srv/flowyard"})
    text = page(unwritable).text
    assert "/srv/flowyard/flowyard.db" in text and "sudo chown -R 1000:1000 /srv/flowyard" in text


def test_page_says_whether_flowyard_tries_again():
    unreachable = DatabaseUnavailable("PostgreSQL at {host}:{port} does not accept the connection yet: {reason}",
                                      {"host": "db", "port": 5432, "reason": "Connection refused"}, retryable=True)
    assert "starts by itself once the database answers" in page(unreachable).text
    assert "restart Flowyard" in page(MISSING_FOLDER).text


KEY_MESSAGE = "The encryption key (FLOWYARD_ENCRYPTION_KEY) is not the one this instance was set up with."
REVISION = "The database is not at the revision this Flowyard needs."


@pytest.mark.parametrize(("error", "key", "advice"), [
    (EncryptionKeyChanged(KEY_MESSAGE), "The encryption key is not the one the stored secrets were written with.",
     KEY_MESSAGE),
    (DatabaseTooNew("Database revision ffff is newer than this Flowyard; upgrade Flowyard."), REVISION,
     "Database revision ffff is newer than this Flowyard; upgrade Flowyard."),
    (DatabaseTooOld("Run: python manage.py migrate"), REVISION, "Run: python manage.py migrate"),
    (ForeignKeyViolation("Migration 0002 leaves rows"), REVISION, "Migration 0002 leaves rows"),
    (ConfigError("FLOWYARD_PORT must be a whole number, not 'x'"), "Flowyard cannot start with this configuration.",
     "FLOWYARD_PORT must be a whole number, not 'x'"),
], ids=["encryption-key", "too-new", "too-old", "foreign-key", "config"])
def test_start_errors_are_explained_with_their_english_message(error, key, advice):
    problem = outage.problem_for(error)
    assert (problem.key, problem.retryable) == (key, False)
    for language in ("en", "cs"):
        assert problem.advice(language) == advice  # the error's own words, in English
    assert problem.sentence("en") == key and problem.sentence("cs") != key


@pytest.mark.parametrize("retryable", [True, False])
def test_database_problems_keep_their_explanation(retryable):
    error = DatabaseUnavailable("The SQLite database {path} is busy: {reason}",
                                {"path": "/srv/flowyard.db", "reason": "database is locked"},
                                advice_key="Another program, or a second Flowyard, keeps it locked. If this does not "
                                           "pass, stop it.", retryable=retryable)
    problem = outage.problem_for(error)
    assert (problem.key, problem.values, problem.advice_key, problem.retryable) == (
        error.key, error.values, error.advice_key, retryable)
    assert problem.sentence("en") == "The SQLite database /srv/flowyard.db is busy: database is locked"


def test_an_error_without_an_explanation_is_refused():
    with pytest.raises(TypeError):
        outage.problem_for(RuntimeError("boom"))
