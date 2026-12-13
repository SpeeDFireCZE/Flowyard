# SPDX-License-Identifier: AGPL-3.0-or-later
"""Instance-wide settings kept in the settings table (one row per key).

Secret values (passwords of mail servers and the like) are stored only encrypted and are
read through get_secret(); the plain get() refuses them so a secret cannot end up in a
page or an API answer by accident.

The id of the encryption key (not the key) is kept too: check_encryption_key() refuses to
start with a different key than the one the stored secrets were written with, and takes a
new key over when nothing is encrypted yet.

The sign-in settings (flowyard.auth.settings checks and changes them) are rows here too: the switch
of local sign-in and the LDAP directory, one row per field under "ldap.", the bind password a
secret. Their defaults are below."""
from __future__ import annotations

import logging
from pathlib import Path

from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import ColumnElement, delete, func, inspect, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit
from .i18n_keys import N_
from .config import DEFAULT_WORKERS, MOST_WORKERS, ConfigError
from .db import Database, lock_row
from .i18n import LANGUAGES
from .models import Credential, OidcProvider, SecretStore, Setting, User, WebhookToken
from .secret_box import SecretBox

DEFAULT_LANGUAGE_KEY = "default_language"
FALLBACK_LANGUAGE = "en"
ENCRYPTION_KEY_ID_KEY = "encryption_key_id"
FORGET_KEY_COMMAND = "python manage.py forget-encryption-key --discard-secrets"
# The API settings (Settings > API) and their defaults; read them through the functions at the end.
API_OWN_KEY_LIMIT_KEY = "api.own_key_limit"
API_LOG_RETENTION_DAYS_KEY = "api.log_retention_days"
DEFAULT_API_OWN_KEY_LIMIT = 5
DEFAULT_API_LOG_RETENTION_DAYS = 30
# What Settings > API stores: a limit of 0 (none) to 100 keys, a log kept 1 to 3650 days (ten years).
API_OWN_KEY_LIMIT_RANGE = (0, 100)
API_LOG_RETENTION_DAYS_RANGE = (1, 3650)
# How much of runs is kept and how long they may take (design of runs, B1, B12; Settings → Runs
# comes in plan 13): key -> (default, lowest, highest), in the unit of the key's name.
RUN_LIMITS = {
    "runs.data_store_kb": (1024, 64, 16384),  # a step's input or output is stored whole up to this
    "runs.max_minutes": (10, 1, 120),
    "runs.file_max_mb": (100, 1, 2048),
    "runs.files_max_mb": (1024, 1, 20480),  # the files of one run together
    "runs.keep_days": (30, 1, 3650),  # the upkeep deletes finished runs older than this
    "runs.keep_per_workflow": (1000, 10, 100_000),  # ... and the oldest finished past this many a workflow
    # a workflow's last versions kept (plan 30; 0: all); those in UAT, production or a run's are kept besides
    "runs.versions_kept": (50, 0, 100_000),
    # runs at once on each server (plan 75); FLOWYARD_WORKERS, when set, wins
    "runs.workers": (DEFAULT_WORKERS, 1, MOST_WORKERS),
}
RUNS_CHANGED = "settings.runs_changed"
# Settings → Log: the log file rotates at this size and keeps this many older files.
LOG_MAX_MB_KEY = "log.max_mb"
LOG_BACKUPS_KEY = "log.backups"
DEFAULT_LOG_MAX_MB = 10
DEFAULT_LOG_BACKUPS = 5
LOG_MAX_MB_RANGE = (1, 100)
LOG_BACKUPS_RANGE = (0, 50)
# Sign-in (Settings > Sign-in): local sign-in is on until an owner turns it off ("0").
LOCAL_SIGN_IN_KEY = "auth.local_enabled"
# The LDAP directory: one row per field, "ldap.<field>" (a yes or no as "1" or "0", the mappings as
# JSON); the bind password is a secret of its own.
LDAP_KEY_PREFIX = "ldap."
# A kept secret is for the place it was entered for: a setting whose address changes asks for it again
SECRET_AGAIN = N_("Type it again: the address changed.")
LDAP_PASSWORD_KEY = "ldap.bind_password"
LDAP_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "server_url": "",
    "security": "starttls",
    "verify_certificate": True,
    "bind_dn": "",
    "base_dn": "",
    "user_filter": "(|(uid={username})(mail={username}))",
    "email_attribute": "mail",
    "name_attribute": "cn",
    "group_base_dn": "",
    "group_filter": "(&(objectClass=groupOfNames)(member={dn}))",
    "required_group": "",
    # [{"group": normalized DN, "group_id": id} | {"group": normalized DN, "role": "admin"}]
    "mappings": [],
}

log = logging.getLogger("flowyard.instance_settings")


class EncryptionKeyChanged(ConfigError):
    """The configured encryption key is not the one this instance's secrets are stored with."""


def get(db: Session, key: str, default: str | None = None) -> str | None:
    row = db.get(Setting, key)
    if row is None:
        return default
    if row.is_secret:
        raise ValueError(f"setting {key!r} is secret; use get_secret()")
    return row.value


def set(db: Session, key: str, value: str) -> None:  # noqa: A001 - the module's natural verb
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value, is_secret=False))
    else:
        row.value, row.is_secret = value, False


def remove(db: Session, key: str) -> bool:
    """Delete a setting, secret or not; whether there was one."""
    return bool(db.execute(delete(Setting).where(Setting.key == key)).rowcount)


def get_secret(db: Session, key: str, box: SecretBox) -> str | None:
    row = db.get(Setting, key)
    if row is None:
        return None
    if not row.is_secret:
        raise ValueError(f"setting {key!r} is not secret; use get()")
    return box.decrypt(row.value)


def set_secret(db: Session, key: str, value: str, box: SecretBox) -> None:
    encrypted = box.encrypt(value)
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=encrypted, is_secret=True))
    else:
        row.value, row.is_secret = encrypted, True


def _encrypted_rows() -> list[tuple[type, ColumnElement[bool], dict[str, Any] | None]]:
    """Where values encrypted with the instance's key are stored, as (model, which rows, what
    forgetting the key writes to them: None deletes the rows). Secret settings go; an OpenID
    Connect provider stays, turned off and without its client secret, until an owner enters the
    secret again. Later stages add their encrypted tables here (credentials and the like), so
    every check below covers them too."""
    return [(Setting, Setting.is_secret.is_(True), None),
            (OidcProvider, OidcProvider.client_secret.is_not(None), {"client_secret": None, "enabled": False}),
            # a credential stays without its values (plan 21): somebody who manages it enters them again
            (Credential, or_(Credential.production_values.is_not(None), Credential.uat_values.is_not(None)),
             {"production_values": None, "uat_values": None}),
            # a connection to a vault stays without how it signs in (plan 24): an admin enters it again
            (SecretStore, SecretStore.secret.is_not(None), {"secret": None}),
            # a Webhook's tokens go (plan 28): none yet, so its calls get 401 until its window makes new ones
            (WebhookToken, true(), None)]


def _present_encrypted_rows(db: Session) -> list[tuple[type, ColumnElement[bool], dict[str, Any] | None]]:
    """_encrypted_rows() of the tables the database has. The values are also counted before
    migrations (check_encryption_key_before_migration): a table that a later migration creates
    may not exist yet then, and holds nothing."""
    tables = inspect(db.connection())
    return [entry for entry in _encrypted_rows() if tables.has_table(entry[0].__tablename__)]


def count_encrypted_values(db: Session) -> int:
    """How many values in the database are encrypted with the instance's key (0: a new key
    loses nothing)."""
    return sum(db.scalar(select(func.count()).select_from(model).where(rows)) or 0
               for model, rows, _forgotten in _present_encrypted_rows(db))


def _key_changed_message(current: str, recorded: str, encrypted: int, key_file: Path) -> str:
    return (f"The encryption key (FLOWYARD_ENCRYPTION_KEY, otherwise the file {key_file}) is not the one "
            f"this instance was set up with: key id {current}, expected {recorded}, and {encrypted} stored "
            "value(s) can only be decrypted with the old key. Restore the old key - set FLOWYARD_ENCRYPTION_KEY "
            f"to it or put the old encryption_key file back at {key_file} - and start again. Only if the old key "
            f"is lost for good, as a last resort: {FORGET_KEY_COMMAND} deletes those values (enter them again "
            "afterwards) and makes this key the instance's key. Refusing to start.")


def _adopt_new_key(db: Session, current: str, key_file: Path) -> str | None:
    """Another key than the recorded one: take it over if nothing is encrypted, else refuse.
    Returns the id it replaced (None: another process took the same key over meanwhile)."""
    row = db.get(Setting, ENCRYPTION_KEY_ID_KEY)
    lock_row(db, row)  # two processes starting with the same new key: only one takes it over
    recorded = row.value
    if recorded == current:
        return None
    encrypted = count_encrypted_values(db)
    if encrypted:
        raise EncryptionKeyChanged(_key_changed_message(current, recorded, encrypted, key_file))
    row.value = current
    audit.record(db, "settings.encryption_key_replaced", target_type="settings", target_id=ENCRYPTION_KEY_ID_KEY,
                 details={"from_id": recorded, "to_id": current})
    return recorded


def check_encryption_key(database: Database, key: str, key_file: Path) -> None:
    """Make sure the configured encryption key can decrypt what the database holds.

    The first start records the key's id (not the key). A later start with another key
    refuses while values encrypted with the old key are stored (the new key cannot decrypt
    them); while nothing is encrypted it takes the new key over - records its id, logs a
    warning and writes an audit event - so a lost data directory (Docker without a volume
    for it, a backup restored elsewhere) does not lock the instance out. Without the check
    a lost data directory would silently get a new key file."""
    current = SecretBox.key_id(key)
    replaced = None
    try:
        with database.session() as db:
            recorded = get(db, ENCRYPTION_KEY_ID_KEY)
            if recorded is None:  # insert only: never overwrite an id stored meanwhile
                db.add(Setting(key=ENCRYPTION_KEY_ID_KEY, value=current, is_secret=False))
            elif recorded != current:
                replaced = _adopt_new_key(db, current, key_file)
    except IntegrityError:  # another process starting at the same moment recorded its id first
        with database.session() as db:
            recorded = get(db, ENCRYPTION_KEY_ID_KEY)
        if recorded != current:
            # Not taken over: the other process runs with its key, which the database would no
            # longer name.
            raise EncryptionKeyChanged(
                f"Another Flowyard process started at the same moment with a different encryption key "
                f"(key id {recorded}; this one has {current}, from FLOWYARD_ENCRYPTION_KEY, otherwise the file "
                f"{key_file}). All processes of one instance need the same key. Refusing to start.") from None
    if replaced is not None:
        log.warning("The encryption key changed (key id %s, before %s) and nothing in the database was encrypted "
                    "with the old one, so the new key was taken over. Keep it from now on: back up %s (or "
                    "FLOWYARD_ENCRYPTION_KEY) together with the database.", current, replaced, key_file)


def check_encryption_key_before_migration(database: Database, key: str, key_file: Path) -> None:
    """Refuse a key that cannot decrypt the stored values before the schema is migrated, so a
    start with the wrong key leaves an existing database as it was (going back needs no
    downgrade). Only reads: recording the id and taking a new key over are left to
    check_encryption_key() on the migrated schema. A new, empty database is skipped."""
    current = SecretBox.key_id(key)
    recorded, encrypted = encryption_key_status(database)
    if recorded not in (None, current) and encrypted:
        raise EncryptionKeyChanged(_key_changed_message(current, recorded, encrypted, key_file))


def encryption_key_status(database: Database) -> tuple[str | None, int]:
    """(the recorded key id, how many values are encrypted with it) - only reads, so it may run
    before migrations: it reads only columns the first schema has, and a database without the
    settings table (new and empty) gives (None, 0)."""
    if not inspect(database.engine).has_table(Setting.__tablename__):
        return None, 0
    with database.session() as db:
        recorded = db.scalar(select(Setting.value).where(Setting.key == ENCRYPTION_KEY_ID_KEY))
        return recorded, count_encrypted_values(db)


def forget_encryption_key(database: Database, key: str) -> int | None:
    """The last resort when the old encryption key is lost for good: delete every value
    encrypted with it (as _encrypted_rows() says), record `key` as the instance's key and write
    an audit event, in one transaction. Returns how many values were deleted. None (nothing
    changed) when no key is recorded yet or `key` is the recorded one: then its values can be
    decrypted."""
    current = SecretBox.key_id(key)
    with database.session() as db:
        row = db.get(Setting, ENCRYPTION_KEY_ID_KEY)
        if row is None:
            return None
        lock_row(db, row)  # a server starting meanwhile waits, then finds the new id
        recorded = row.value
        if recorded == current:
            return None
        discarded = sum(db.execute((delete(model) if forgotten is None else update(model).values(forgotten))
                                   .where(rows).execution_options(synchronize_session=False)).rowcount
                        for model, rows, forgotten in _present_encrypted_rows(db))
        row.value = current
        audit.record(db, "settings.encryption_key_forgotten", target_type="settings",
                     target_id=ENCRYPTION_KEY_ID_KEY,
                     details={"from_id": recorded, "to_id": current, "discarded": discarded})
    return discarded


def stored_default_language(db: Session) -> str | None:
    """The instance's language as somebody chose it (at setup or in the settings); None while
    nobody has - or the stored one is no longer shipped -, so English applies."""
    code = get(db, DEFAULT_LANGUAGE_KEY)
    return code if code in LANGUAGES else None


def instance_language(db: Session) -> str:
    """The language of a request whose user chose none (or nobody is signed in): the stored
    default, else English - the source, of which Czech is a translation; the browser's
    Accept-Language picks nothing. The pages (web.SessionMiddleware), My account and the API all
    ask here, so they never disagree."""
    return stored_default_language(db) or FALLBACK_LANGUAGE


def set_default_language(db: Session, code: str, *, actor: User, ip: str | None) -> None:
    """Store the instance's language. The audit record names the stored one before it (None:
    nothing was stored, the instance was in English). The language already stored changes
    nothing: no write, no record."""
    if code not in LANGUAGES:
        raise ValueError(f"unknown language {code!r}")
    if get(db, DEFAULT_LANGUAGE_KEY) == code:
        return
    previous = stored_default_language(db)
    set(db, DEFAULT_LANGUAGE_KEY, code)
    audit.record(db, "settings.default_language_changed", actor=actor, target_type="settings",
                 target_id=DEFAULT_LANGUAGE_KEY, details={"from": previous, "to": code}, ip=ip)


SIDEBAR_KEY = "interface.sidebar"
SIDEBARS = ("expanded", "folded")


def sidebar_default(db: Session) -> str:
    """The side panel of everybody without a choice of their own (plan 51): expanded unless an admin chose."""
    stored = get(db, SIDEBAR_KEY)
    return stored if stored in SIDEBARS else "expanded"


def set_sidebar_default(db: Session, value: str, *, actor: User, ip: str | None) -> None:
    if value not in SIDEBARS:
        raise ValueError(f"unknown side panel {value!r}")
    previous = sidebar_default(db)
    if previous == value:
        return
    set(db, SIDEBAR_KEY, value)
    audit.record(db, "settings.sidebar_changed", actor=actor, target_type="settings", target_id=SIDEBAR_KEY,
                 details={"from": previous, "to": value}, ip=ip)


# Where a new credential keeps its values (the owner, 7. 12.): Flowyard ("") or a connection to a vault, and whether
# people may choose another place (off: an admin's place is kept whatever a form says; an admin still chooses).
CREDENTIAL_STORE_KEY = "credentials.store"
CREDENTIAL_STORE_LOCKED_KEY = "credentials.store_locked"


def credential_store_default(db: Session) -> int | None:
    """The connection a new credential starts in; None: Flowyard (also when the connection chosen is gone)."""
    stored = get(db, CREDENTIAL_STORE_KEY) or ""
    if not (stored.isascii() and stored.isdigit()):
        return None
    return int(stored) if db.get(SecretStore, int(stored)) is not None else None


def credential_store_locked(db: Session) -> bool:
    return get(db, CREDENTIAL_STORE_LOCKED_KEY) == "1"


def set_credential_store_policy(db: Session, store_id: int | None, *, locked: bool, actor: User,
                                ip: str | None) -> None:
    """ValueError for a connection that is not there."""
    if store_id is not None and db.get(SecretStore, store_id) is None:
        raise ValueError(f"no secret store {store_id}")
    before = {"store": credential_store_default(db), "locked": credential_store_locked(db)}
    after = {"store": store_id, "locked": bool(locked)}
    if before == after:
        return
    set(db, CREDENTIAL_STORE_KEY, "" if store_id is None else str(store_id))
    set(db, CREDENTIAL_STORE_LOCKED_KEY, "1" if locked else "0")
    audit.record(db, "settings.credential_store_changed", actor=actor, target_type="settings",
                 target_id=CREDENTIAL_STORE_KEY, details={"from": before, "to": after}, ip=ip)


def local_sign_in_enabled(db: Session) -> bool:
    """Whether people sign in with the password of a local account (the local admins with a
    password always may, at /login?local=1)."""
    return get(db, LOCAL_SIGN_IN_KEY) != "0"


def _count_setting(db: Session, key: str, default: int) -> int:
    """A setting that holds a whole number of 0 or more; `default` while none is stored or the
    stored text is not such a number (the settings page stores only valid ones)."""
    stored = get(db, key)
    if stored is None or not stored.isascii() or not stored.isdigit():
        return default
    return int(stored)


def api_own_key_limit(db: Session) -> int:
    """At most this many active (not disabled) API keys of their own per account; 0 turns the
    limit off. Keys made before the limit was lowered keep working (R8)."""
    return _count_setting(db, API_OWN_KEY_LIMIT_KEY, DEFAULT_API_OWN_KEY_LIMIT)


def api_log_retention_days(db: Session) -> int:
    """How many days the log of API requests keeps its rows (R9)."""
    return _count_setting(db, API_LOG_RETENTION_DAYS_KEY, DEFAULT_API_LOG_RETENTION_DAYS)


def _check_whole(key: str, value: int, allowed: tuple[int, int]) -> None:
    """ValueError unless `value` is a whole number within `allowed`."""
    low, high = allowed
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{key} must be a whole number from {low} to {high}")


def _set_count(db: Session, key: str, value: int, allowed: tuple[int, int], default: int, *, actor: User,
               ip: str | None) -> bool:
    """Store a whole-number setting within `allowed` (ValueError outside it), with the audit event
    settings.api_changed. The value it has already - stored, or the default while none is - changes
    nothing: no write, no record (False)."""
    _check_whole(key, value, allowed)
    previous = _count_setting(db, key, default)
    if previous == value:
        return False
    set(db, key, str(value))
    audit.record(db, "settings.api_changed", actor=actor, target_type="settings", target_id=key,
                 details={"setting": key, "from": previous, "to": value}, ip=ip)
    return True


def set_api_own_key_limit(db: Session, value: int, *, actor: User, ip: str | None) -> bool:
    """The most active keys of their own per account (0: no limit); whether it changed."""
    return _set_count(db, API_OWN_KEY_LIMIT_KEY, value, API_OWN_KEY_LIMIT_RANGE, DEFAULT_API_OWN_KEY_LIMIT,
                      actor=actor, ip=ip)


def set_api_log_retention_days(db: Session, value: int, *, actor: User, ip: str | None) -> bool:
    """How many days the log of API requests keeps its rows (1 to 3650); whether it changed."""
    return _set_count(db, API_LOG_RETENTION_DAYS_KEY, value, API_LOG_RETENTION_DAYS_RANGE,
                      DEFAULT_API_LOG_RETENTION_DAYS, actor=actor, ip=ip)


def log_max_mb(db: Session) -> int:
    """The log file rotates once it reaches this many megabytes."""
    return _count_setting(db, LOG_MAX_MB_KEY, DEFAULT_LOG_MAX_MB)


def log_backups(db: Session) -> int:
    """How many rotated log files are kept (0: none)."""
    return _count_setting(db, LOG_BACKUPS_KEY, DEFAULT_LOG_BACKUPS)


def set_log_rotation(db: Session, max_mb: int, backups: int, *, actor: User, ip: str | None) -> bool:
    """Store the log's rotation (ValueError outside LOG_MAX_MB_RANGE / LOG_BACKUPS_RANGE), with one
    audit event settings.changed; values it has already change nothing (False)."""
    _check_whole(LOG_MAX_MB_KEY, max_mb, LOG_MAX_MB_RANGE)
    _check_whole(LOG_BACKUPS_KEY, backups, LOG_BACKUPS_RANGE)
    previous = {LOG_MAX_MB_KEY: log_max_mb(db), LOG_BACKUPS_KEY: log_backups(db)}
    wanted = {LOG_MAX_MB_KEY: max_mb, LOG_BACKUPS_KEY: backups}
    changed = {key: {"from": previous[key], "to": value} for key, value in wanted.items() if previous[key] != value}
    if not changed:
        return False
    for key in changed:
        set(db, key, str(wanted[key]))
    audit.record(db, "settings.changed", actor=actor, target_type="settings", target_id="log",
                 details={"changes": changed}, ip=ip)
    return True


def _run_limit(db: Session, key: str) -> int:
    """A limit of runs (RUN_LIMITS): its default while none is stored or the stored text is no whole
    number, else the stored number within its range."""
    default, lowest, highest = RUN_LIMITS[key]
    return min(highest, max(lowest, _count_setting(db, key, default)))


def run_data_store_bytes(db: Session) -> int:
    """How much of a step's input or of one of its outputs a run stores whole (B1)."""
    return _run_limit(db, "runs.data_store_kb") * 1024


def run_workers(db: Session) -> int:
    """How many runs each server runs at once (plan 75), unless FLOWYARD_WORKERS says (runs.workers.count_for)."""
    return _run_limit(db, "runs.workers")


def run_max_minutes(db: Session) -> int:
    """How long a run may take before it is stopped as an error (B1)."""
    return _run_limit(db, "runs.max_minutes")


def file_max_bytes(db: Session) -> int:
    """The largest file an item of a run may carry (B12)."""
    return _run_limit(db, "runs.file_max_mb") * 2**20


def run_files_max_bytes(db: Session) -> int:
    """How much the files of one run may take together (B12)."""
    return _run_limit(db, "runs.files_max_mb") * 2**20


def http_allowed_hosts(db: Session) -> list[str]:
    """The internal hosts HTTP Request may call (design of runs, B6), one pattern a line
    (flowyard.net.guard); Settings → Runs stores them (plan 13)."""
    return [line.strip() for line in (get(db, "runs.http_allowed_hosts") or "").splitlines() if line.strip()]


TIME_ZONE_KEY = "instance.time_zone"


def _zone(name: str | None) -> ZoneInfo | None:
    if not name or not isinstance(name, str) or name.startswith(("/", ".")) or ".." in name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def time_zone(db: Session) -> ZoneInfo:
    """The instance's time zone (design of runs, B9): the times of the step Schedule and the days of
    insights; UTC while none is stored, or the stored name is no longer known."""
    return _zone(get(db, TIME_ZONE_KEY)) or ZoneInfo("UTC")


def set_time_zone(db: Session, name: str, *, actor: User, ip: str | None) -> None:
    """Store the instance's time zone, an IANA name (Europe/Prague); ValueError for one zoneinfo does
    not know. The zone already stored changes nothing."""
    zone = _zone(name.strip())
    if zone is None:
        raise ValueError(f"unknown time zone {name!r}")
    previous = get(db, TIME_ZONE_KEY)
    if previous == str(zone):
        return
    set(db, TIME_ZONE_KEY, str(zone))
    audit.record(db, "settings.time_zone_changed", actor=actor, target_type="settings", target_id=TIME_ZONE_KEY,
                 details={"from": previous, "to": str(zone)}, ip=ip)


def run_keep_days(db: Session) -> int:
    return _run_limit(db, "runs.keep_days")


def versions_kept(db: Session) -> int:
    return _run_limit(db, "runs.versions_kept")


def run_keep_per_workflow(db: Session) -> int:
    return _run_limit(db, "runs.keep_per_workflow")


class RunSettingsInvalid(ValueError):
    """Some values of Settings → Runs are refused: `problems` is {field: (message key, values)}."""

    def __init__(self, problems: dict[str, tuple[str, dict[str, Any]]]) -> None:
        super().__init__(", ".join(problems))
        self.problems = problems


def set_run_settings(db: Session, limits: dict[str, str], hosts: str, *, actor: User, ip: str | None) -> None:
    """Store Settings → Runs (design of runs, B9): each limit of RUN_LIMITS (by the key without
    "runs.") a whole number in its range, and the internal hosts HTTP Request may call, one host
    pattern a line. RunSettingsInvalid and nothing stored when one is refused."""
    from .net.guard import HostPatternError, parse_host_pattern  # the patterns are the guard's

    problems: dict[str, tuple[str, dict[str, Any]]] = {}
    numbers = {}
    for key, (_default, low, high) in RUN_LIMITS.items():
        field = key.removeprefix("runs.")
        text = str(limits.get(field, "")).strip()
        # at most 9 digits before int(): Python refuses a far longer number (security review of 1.1.2, M8)
        if not (text.isascii() and text.isdigit() and len(text) <= 9 and low <= int(text) <= high):
            problems[field] = (WHOLE_NUMBER, {"low": low, "high": high})
        else:
            numbers[key] = int(text)
    lines = [line.strip() for line in hosts.splitlines() if line.strip()]
    for line in lines:
        try:
            parse_host_pattern(line)
        except HostPatternError:
            problems["http_allowed_hosts"] = (NOT_A_HOST, {"line": line[:100]})
            break
    if problems:
        raise RunSettingsInvalid(problems)
    changed = {key: value for key, value in numbers.items() if _run_limit(db, key) != value}
    for key, value in numbers.items():
        set(db, key, str(value))
    if lines != http_allowed_hosts(db):
        changed["runs.http_allowed_hosts"] = lines
        set(db, "runs.http_allowed_hosts", "\n".join(lines))
    if changed:
        audit.record(db, RUNS_CHANGED, actor=actor, target_type="settings", target_id="runs", details=changed, ip=ip)


WHOLE_NUMBER = N_("Enter a whole number from {low} to {high}.")
NOT_A_HOST = N_("“{line}” is no host: a name, an address or a network, with a port if you like.")
