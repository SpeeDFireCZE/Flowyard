# SPDX-License-Identifier: AGPL-3.0-or-later
"""Runtime configuration read from environment variables.

FLOWYARD_DATA_DIR               default ~/.flowyard (keys and the SQLite database live here)
FLOWYARD_DATABASE_URL           sqlite:///path or postgresql://user@host/database; unset: chosen at the first
                                visit and kept in <data dir>/database.json (dbchoice.py)
FLOWYARD_SECRET_KEY             signs the CSRF tokens of the forms; default: generated once into
                                <data dir>/secret_key (mode 600)
FLOWYARD_ENCRYPTION_KEY         encrypts secrets at rest (a Fernet key); default: generated once
                                into <data dir>/encryption_key (mode 600); the server refuses to
                                start with another key than the one the database's encrypted
                                values were written with (with nothing encrypted it takes the new
                                key over and logs a warning)
FLOWYARD_HOST                   default 127.0.0.1 (Docker images set 0.0.0.0)
FLOWYARD_PORT                   default 8460
FLOWYARD_PUBLIC_URL             e.g. https://flowyard.example.com - the address people use; an
                                extra origin accepted by the Origin check
FLOWYARD_TRUSTED_PROXIES        comma separated IPs/networks of reverse proxies whose
                                X-Forwarded-* headers are believed
FLOWYARD_ALLOWED_HOSTS          comma separated host names the first-admin setup may be opened on,
                                besides IP addresses, localhost and the FLOWYARD_PUBLIC_URL host
FLOWYARD_COOKIE_SECURE          "1" forces Secure cookies, "0" turns them off; default: on when
                                FLOWYARD_PUBLIC_URL starts with https, otherwise per request
                                (an https request, also through a trusted proxy, gets Secure cookies)
FLOWYARD_AUTO_MIGRATE           "0" stops the server from upgrading the database on start
FLOWYARD_SESSION_MAX_AGE_HOURS  default 168 (7 days)
FLOWYARD_EXTERNAL_SESSION_HOURS default 12, at most 168: a sign-in through LDAP or OpenID Connect
                                lasts at most this long (and never longer than the one above), so
                                a person removed from the directory keeps no session for long
FLOWYARD_WORKERS                how many runs this server runs at once (1 to 256); unset: Settings → Runs says
FLOWYARD_DOCKER                 "1" in a Docker image built for Flowyard: Settings → Updates then
                                names the commands of an update (a rebuild) instead of the button
FLOWYARD_LDAP_DEMO_FILE         a JSON file of made-up people that stands in for an LDAP server, for trying
                                sign-in through LDAP out; never for real use

A variable that is "1" or "0" may say true, yes, on or false, no, off as well; anything else stops the start.
"""
from __future__ import annotations

import ipaddress
import os
import re
import secrets
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote_plus, urlsplit

from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, NoSuchModuleError

from .net.hosts import ascii_host

DEFAULT_PORT = 8460
DEFAULT_SESSION_HOURS = 168
DEFAULT_EXTERNAL_SESSION_HOURS = 12
MOST_WORKERS = 256
DEFAULT_WORKERS = 4  # threads that run workflows: Settings → Runs, 1-256 (plan 75), or FLOWYARD_WORKERS when set
MIN_SECRET_KEY_LENGTH = 32


class ConfigError(ValueError):
    """A setting is missing or invalid. The message names the variable or the file."""


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    secret_key: str
    encryption_key: str
    host: str
    port: int
    public_origin: str | None  # "scheme://host[:port]", lower case
    trusted_proxies: tuple[str, ...]
    allowed_hosts: tuple[str, ...]
    cookie_secure: bool | None  # None = decided per request by its scheme
    auto_migrate: bool
    session_max_age: timedelta
    external_session_hours: int = DEFAULT_EXTERNAL_SESSION_HOURS
    in_docker: bool = False  # FLOWYARD_DOCKER: an update is a new image, not a git pull
    ldap_demo_file: Path | None = None  # FLOWYARD_LDAP_DEMO_FILE: a demo directory instead of a server (S8)
    # FLOWYARD_WORKERS: threads that run workflows (design of runs, B5); None: Settings → Runs says (plan 75)
    workers: int | None = DEFAULT_WORKERS
    # where database_url came from: "variable", "choice" (database.json), "before" (an SQLite file), "none"
    database_from: str = "variable"

    @property
    def database_chosen(self) -> bool:
        """False: none chosen yet (plan 27): run.py asks at the first visit; database_url is then unused."""
        return self.database_from != "none"

    def __repr__(self) -> str:  # never show a key or a password from the URL
        return (f"Settings(data_dir={str(self.data_dir)!r}, database_url={redact_url(self.database_url)!r}, "
                f"host={self.host!r}, port={self.port}, public_origin={self.public_origin!r})")


# A parameter of a URL's query: SQLAlchemy splits the query at "&" only, so "#" belongs to a value.
_QUERY_PARAMETER = re.compile(r"(?P<start>[?&](?P<name>[^=&]*)=)[^&]*")


def _hide_password_parameter(match: re.Match[str]) -> str:
    # SQLAlchemy decodes the name before it hands it on (pass%77ord reaches libpq as password).
    if "password" in unquote_plus(match["name"]).lower():
        return match["start"] + "***"
    return match[0]


def redact_url(url: str) -> str:
    """Hide the passwords of a database URL: the one of scheme://user:password@host/db and every
    query parameter whose name, decoded and in lower case, contains "password" (libpq takes the
    password from the query too, and the client key's from sslpassword)."""
    url = _QUERY_PARAMETER.sub(_hide_password_parameter, url)  # first: such a password may contain an "@"
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.rsplit("@", 1)
    if ":" in creds:
        creds = creds.split(":", 1)[0] + ":***"
    return f"{scheme}://{creds}@{host}"


def _ensure_data_dir(path: Path) -> Path:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ConfigError(f"The data directory {path} cannot be created ({error.strerror}). {_give_it(path)}") from None
    try:
        os.chmod(path, 0o700)  # private when we own it; a mount owned by someone else stays as it is
    except OSError:
        pass
    try:
        probe = tempfile.NamedTemporaryFile(dir=path, prefix=".write-test.")
        probe.close()
    except OSError as error:
        raise ConfigError(f"The data directory {path} is not writable ({error.strerror}). {_give_it(path)}") from None
    return path


def _give_it(path: Path) -> str:
    """What to run: the folder given to the user Flowyard runs as (in Docker, the folder mounted at /data;
    review of plan 27, I8), or another folder."""
    if not hasattr(os, "getuid"):
        return "Set FLOWYARD_DATA_DIR to a writable directory."
    uid, gid = os.getuid(), os.getgid()
    return (f"Give it to the user Flowyard runs as, for example: sudo chown -R {uid}:{gid} {path} (in Docker: the "
            "folder mounted there, ./data); or set FLOWYARD_DATA_DIR to a writable directory.")


def _check_secret_key(key: str, source: str) -> str:
    if len(key) < MIN_SECRET_KEY_LENGTH:
        raise ConfigError(f"{source} is empty or shorter than {MIN_SECRET_KEY_LENGTH} characters; "
                          "the pages' forms depend on it, refusing to start.")
    return key


def valid_encryption_key(key: str, source: str) -> str:
    try:
        Fernet(key.encode())
    except (ValueError, TypeError):
        raise ConfigError(f"{source} is not a valid encryption key "
                          "(expected 32 url-safe base64-encoded bytes).") from None
    return key


def _read_key_file(key_file: Path) -> str:
    try:
        return key_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as error:
        reason = error.strerror if isinstance(error, OSError) else "not a text file"
        raise ConfigError(f"The key file {key_file} cannot be read ({reason}); check its owner and "
                          "permissions. Do not delete it: a new key makes stored secrets unreadable "
                          "(encryption_key).") from None


def _check_database_url(url: str) -> str:
    try:
        parsed = make_url(url)
        parsed.get_dialect()
    except (ArgumentError, NoSuchModuleError, ValueError):
        raise ConfigError("FLOWYARD_DATABASE_URL is not a database URL Flowyard can use "
                          "(sqlite:///path or postgresql://user@host/database).") from None
    if parsed.get_backend_name() not in ("sqlite", "postgresql"):
        raise ConfigError(f"FLOWYARD_DATABASE_URL: {parsed.get_backend_name()} is not supported; "
                          "use SQLite or PostgreSQL.")
    return url


def _put_in_place(temp_name: str, key_file: Path) -> None:
    """The finished file under its name, FileExistsError when somebody made one meanwhile."""
    try:
        os.link(temp_name, key_file)
    except FileExistsError:
        raise
    except OSError:  # a file system without hard links (a memory card, some network drives)
        with open(os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
            handle.write(Path(temp_name).read_bytes())


def _key_from_env_or_file(env: Mapping[str, str], variable: str, key_file: Path,
                          generate: Callable[[], str], check: Callable[[str, str], str]) -> str:
    """Use the variable if set, otherwise read or create the key file (mode 600).

    A new file is written completely to a temporary file first and then hard-linked into
    place (atomic, fails if it exists), so a concurrent reader never sees a partial key."""
    from_env = env.get(variable, "").strip()
    if from_env:
        return check(from_env, variable)
    if key_file.exists():
        return check(_read_key_file(key_file), str(key_file))
    key = generate()
    fd, temp_name = tempfile.mkstemp(dir=key_file.parent, prefix=f".{key_file.name}.")  # mode 600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(key)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            _put_in_place(temp_name, key_file)
        except FileExistsError:  # created concurrently by another process: use theirs
            return check(_read_key_file(key_file), str(key_file))
    finally:
        os.unlink(temp_name)
    return key


def parse_trusted_proxies(text: str) -> tuple[str, ...]:
    entries = tuple(part for part in text.replace(",", " ").split() if part)
    for entry in entries:
        try:
            ipaddress.ip_network(entry, strict=False)
        except ValueError:
            raise ConfigError(f"FLOWYARD_TRUSTED_PROXIES: {entry!r} is not an IP address or network") from None
    return entries


def parse_public_origin(text: str) -> str | None:
    """'https://flowyard.example.com[:port][/]' -> 'https://flowyard.example.com[:port]'."""
    text = text.strip().rstrip("/").lower()
    if not text:
        return None
    parts = urlsplit(text)
    try:
        parts.port  # noqa: B018 - validates the port
    except ValueError:
        raise ConfigError("FLOWYARD_PUBLIC_URL has an invalid port") from None
    # as a browser sends it: https://bücher.example is https://xn--bcher-kva.example to it, and every form was refused
    netloc = parts.netloc if parts.netloc.isascii() else (
        (ascii_host(parts.hostname or "") or "") + (f":{parts.port}" if parts.port else ""))
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.path or parts.query \
            or parts.username or not netloc:
        raise ConfigError("FLOWYARD_PUBLIC_URL must look like https://host[:port] (no path)")
    return f"{parts.scheme}://{netloc}"


def parse_allowed_hosts(text: str) -> tuple[str, ...]:
    """Host names (no scheme, port or path), lower case, as a browser sends them."""
    hosts = []
    for part in text.replace(",", " ").split():
        host = part.lower().rstrip(".")
        host = host if host.isascii() else ascii_host(host) or host
        if not host.isascii() or not all(ch.isalnum() or ch in "-." for ch in host):
            raise ConfigError(f"FLOWYARD_ALLOWED_HOSTS: {part!r} is not a host name")
        hosts.append(host)
    return tuple(hosts)


def _int_setting(env: Mapping[str, str], variable: str, default: int, high: int) -> int:
    """A whole number from 1 to `high`."""
    raw = env.get(variable, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{variable} must be a whole number, not {raw!r}") from None
    if not 1 <= value <= high:
        raise ConfigError(f"{variable} must be between 1 and {high}, not {value}")
    return value


def _yes_or_no(env: Mapping[str, str], variable: str) -> bool | None:
    """None while the variable is not set."""
    raw = env.get(variable, "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    if raw:
        raise ConfigError(f"{variable} must be 1 or 0, not {raw!r}")
    return None


def _cookie_secure(env: Mapping[str, str], public_origin: str | None) -> bool | None:
    said = _yes_or_no(env, "FLOWYARD_COOKIE_SECURE")
    return True if said is None and public_origin and public_origin.startswith("https://") else said


def _database(env: Mapping[str, str], data_dir: Path) -> tuple[str, str]:
    """(the database URL, Settings.database_from): FLOWYARD_DATABASE_URL, else the stored choice, else an SQLite file
    from before the choice (plan 27), else none yet (SQLite's default, unused until the admin chooses)."""
    from . import dbchoice

    if env.get("FLOWYARD_DATABASE_URL"):
        return _check_database_url(env["FLOWYARD_DATABASE_URL"]), "variable"
    damaged = (f"{data_dir / dbchoice.FILE} cannot be read: {{error}}. Correct or delete it (Flowyard then asks for "
               "the database again), or set FLOWYARD_DATABASE_URL.")
    try:
        stored = dbchoice.load(data_dir)
        url = _check_database_url(dbchoice.url_of(stored, data_dir)) if stored is not None else None
    except (dbchoice.Damaged, ValueError, TypeError, ConfigError) as error:  # never a traceback (review I4, M14)
        raise ConfigError(damaged.format(error=error)) from None
    if stored is not None and url is not None:
        file = dbchoice.sqlite_path(stored, data_dir) if stored["kind"] == "sqlite" and stored.get("path") else None
        if file is not None and not file.exists():  # never a new empty instance (review of plans 74-75, I3)
            # its name only: the outage page says it to anyone (security review of 1.1.2, M9); database.json has it
            raise ConfigError(f"SQLite's file {file.name}, chosen in {dbchoice.FILE} in the data folder, is missing: "
                              "put it back (or mount its disk) and start again, or delete "
                              f"{dbchoice.FILE} to choose the database anew.")
        return url, "choice"
    sqlite = data_dir / dbchoice.SQLITE_FILE
    return f"sqlite:///{sqlite}", "before" if sqlite.exists() else "none"


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    data_dir = _ensure_data_dir(Path(env.get("FLOWYARD_DATA_DIR") or Path.home() / ".flowyard"))
    public_origin = parse_public_origin(env.get("FLOWYARD_PUBLIC_URL", ""))
    database_url, database_from = _database(env, data_dir)
    return Settings(
        data_dir=data_dir,
        database_url=database_url,
        database_from=database_from,
        secret_key=_key_from_env_or_file(env, "FLOWYARD_SECRET_KEY", data_dir / "secret_key",
                                         lambda: secrets.token_urlsafe(48), _check_secret_key),
        encryption_key=_key_from_env_or_file(env, "FLOWYARD_ENCRYPTION_KEY", data_dir / "encryption_key",
                                             lambda: Fernet.generate_key().decode(), valid_encryption_key),
        host=env.get("FLOWYARD_HOST", "").strip() or "127.0.0.1",
        port=_int_setting(env, "FLOWYARD_PORT", DEFAULT_PORT, 65535),
        public_origin=public_origin,
        trusted_proxies=parse_trusted_proxies(env.get("FLOWYARD_TRUSTED_PROXIES", "")),
        allowed_hosts=parse_allowed_hosts(env.get("FLOWYARD_ALLOWED_HOSTS", "")),
        cookie_secure=_cookie_secure(env, public_origin),
        auto_migrate=_yes_or_no(env, "FLOWYARD_AUTO_MIGRATE") is not False,
        session_max_age=timedelta(hours=_int_setting(env, "FLOWYARD_SESSION_MAX_AGE_HOURS",
                                                     DEFAULT_SESSION_HOURS, 24 * 365)),
        external_session_hours=_int_setting(env, "FLOWYARD_EXTERNAL_SESSION_HOURS", DEFAULT_EXTERNAL_SESSION_HOURS,
                                            DEFAULT_SESSION_HOURS),
        in_docker=bool(_yes_or_no(env, "FLOWYARD_DOCKER")),
        ldap_demo_file=Path(demo) if (demo := env.get("FLOWYARD_LDAP_DEMO_FILE", "").strip()) else None,
        workers=_int_setting(env, "FLOWYARD_WORKERS", 0, MOST_WORKERS) or None,  # unset: the setting
    )
