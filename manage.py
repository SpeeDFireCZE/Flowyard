# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maintenance from the command line.

What it is for: things that must work without signing in - preparing the database, the
first admin on a server without a browser, a forgotten password.

    python manage.py migrate                                     bring the database to the newest schema
    python manage.py create-admin --email EMAIL --name NAME      create the first admin
    python manage.py reset-password --email EMAIL                set a new password (signs the user out everywhere)
    python manage.py users                                       list the accounts
    python manage.py disable --email EMAIL                       disable an account (signs it out everywhere)
    python manage.py enable --email EMAIL                        let a disabled account sign in again
    python manage.py set-role --email EMAIL --role ROLE          admin or member (signs the user out everywhere)
    python manage.py revoke-sessions --email EMAIL               sign an account out everywhere
    python manage.py change-encryption-key --yes                 a new encryption key, and every stored secret written
                                                                 with it (stop Flowyard first)
    python manage.py forget-encryption-key [--discard-secrets]   last resort after losing the encryption key:
                                                                 delete what it encrypted, use the configured key
    python manage.py backup                                      back the database up now (Settings → Tasks's folder)
    python manage.py backups                                     list the backups
    python manage.py restore FILE --yes                          restore a backup or its downloaded .tar (stop
                                                                 Flowyard first; what is there is backed up before,
                                                                 unless --no-backup-first)

Passwords are typed interactively, or taken from FLOWYARD_ADMIN_PASSWORD and
FLOWYARD_NEW_PASSWORD (for scripts); a new encryption key from FLOWYARD_NEW_ENCRYPTION_KEY.
Whoever can run this script can read the database anyway, so it needs no other permission.

The account commands act as the system through flowyard.users_admin: an admin of the instance
that is no account, but the instance always keeps an active local admin with a password. Team
projects a disabled account was the last owner of stay without an owner, for an admin to appoint
one. Their audit events name "manage.py".
"""
from __future__ import annotations

import argparse
import getpass
import http.client
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from flowyard import (accounts, api_keys, audit, backups, db_pool, instance_settings, key_change, password_links,
                      users_admin, web_sessions)
from flowyard.auth import settings as sign_in_settings
from flowyard.config import ConfigError, Settings, load_settings, valid_encryption_key
from flowyard.db import Database, database_error_text
from flowyard.dbmigrate import DatabaseTooNew, current_revision, upgrade_to_head
from flowyard.i18n import translate_with
from flowyard.models import INSTANCE_ROLES, User, utcnow
from flowyard.projects import Invalid, NotFound
from flowyard.roles import Forbidden
from flowyard.secret_box import SecretBox


class CommandError(Exception):
    """A problem to report on one line (no traceback)."""


def _password(*variables: str) -> str:
    from_env = next((os.environ[one] for one in variables if one in os.environ), None)
    if from_env is not None:
        password = from_env
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Password again: ") != password:
            raise CommandError("The passwords do not match.")
    if problem := accounts.password_problem(password):
        raise CommandError(_english(problem))
    return password


def _english(key: str) -> str:
    return translate_with(key, "en", min=accounts.MIN_PASSWORD_LENGTH, max=accounts.MAX_NAME_LENGTH)


def _migrate(database_url: str) -> None:
    upgrade_to_head(database_url)
    print(f"Database is at revision {current_revision(database_url)}")


def _create_admin(database: Database, email: str, name: str) -> None:
    password = _password("FLOWYARD_ADMIN_PASSWORD", "FLOWYARD_OWNER_PASSWORD")  # its older name
    with database.session() as session:
        try:
            address = accounts.create_first_admin(session, email=email, name=name, password=password).email
        except accounts.SetupAlreadyDone:
            raise CommandError("An admin exists already; sign in, or use reset-password.") from None
        except ValueError as problem:
            raise CommandError(_english(str(problem))) from None
    # Only after the commit: success is reported for an admin that really exists.
    print(f"Admin {address} created.")


def _reset_password(database: Database, email: str) -> None:
    address = accounts.normalize_email(email)
    # Look up, prompt, write: three steps, so no transaction stays open while the administrator
    # types (on PostgreSQL it would sit "idle in transaction" and block migrations).
    with database.session() as session:
        found = session.execute(select(User.id, User.auth_source).where(User.email == address)).one_or_none()
    if found is None:
        raise CommandError(f"No account with the email {address}.")
    user_id, auth_source = found
    if auth_source != "local":  # sign-in would never check a password stored here
        raise CommandError(f"The account {address} is managed by its directory ({auth_source}); "
                           "change its password there. Nothing was changed.")
    password_hash = accounts.hash_password(_password("FLOWYARD_NEW_PASSWORD"))
    with database.session() as session:
        # By id and address: what the administrator named, if it is still there after they typed.
        user = session.scalar(select(User).where(User.id == user_id, User.email == address))
        if user is None:
            raise CommandError(f"The account {address} was removed meanwhile; nothing was changed.")
        user.password_hash = password_hash
        password_links.forget_links(session, user.id)  # an invitation or reset link no longer sets it
        signed_out = web_sessions.revoke_user_sessions(session, user.id)
        keys = api_keys.revoke_own_keys(session, user.id)  # as a password set in Settings: one made by an intruder goes
        audit.record(session, "user.password_reset_cli", target_type="user", target_id=user.id)
    print(f"Password of {address} changed; {signed_out} session(s) ended"
          + (f", {keys} API key(s) deleted." if keys else "."))


def _users(database: Database) -> None:
    with database.session() as session:
        rows = users_admin.list_users(session, users_admin.SYSTEM)
    if not rows:
        print("No accounts yet; create the first admin with create-admin.")
        return
    table = [("ID", "EMAIL", "NAME", "ROLE", "SOURCE", "STATE", "LAST SIGN-IN")]
    table += [(str(row.id), row.email, row.name, row.instance_role, row.auth_source,
               "disabled" if row.disabled else "active",
               row.last_login_at.strftime("%Y-%m-%d %H:%M UTC") if row.last_login_at else "never") for row in rows]
    widths = [max(len(row[column]) for row in table) for column in range(len(table[0]))]
    for row in table:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip())


def _refusal(error: Invalid) -> CommandError:
    """Why users_admin refused, in English."""
    reasons = " ".join(translate_with(problem.message, "en", **problem.values) for problem in error.problems)
    return CommandError(f"{reasons} Nothing was changed.")


def _report(command: str, address: str, change: users_admin.Change, role: str | None) -> str:
    if command == "revoke-sessions":
        return f"{change.sessions_ended} session(s) of {address} ended."
    if command == "set-role":
        return (f"{address} is now {role}; {change.sessions_ended} session(s) ended." if change.changed
                else f"{address} is {role} already; nothing was changed.")
    state = "disabled" if command == "disable" else "enabled"
    if not change.changed:
        return f"{address} is {state} already; nothing was changed."
    if command == "enable":
        return f"{address} enabled."
    text = f"{address} disabled; {change.sessions_ended} session(s) ended."
    if change.left_without_owner:
        text += (f" These team projects have no owner now: {', '.join(change.left_without_owner)}. An "
                 "admin of the instance adds one in each project's Permissions.")
    return text


def _change_account(database: Database, command: str, email: str, role: str | None) -> None:
    """disable, enable, set-role and revoke-sessions, as the system (users_admin.SYSTEM)."""
    address = accounts.normalize_email(email)
    missing = f"No account with the email {address}."
    with database.session() as session:
        user_id = session.scalar(select(User.id).where(User.email == address))
        if user_id is None:
            raise CommandError(missing)
        system = users_admin.SYSTEM
        try:
            if command == "set-role":
                change = users_admin.set_role(session, system, user_id, role)
            else:
                change = {"disable": users_admin.disable, "enable": users_admin.enable,
                          "revoke-sessions": users_admin.revoke_sessions}[command](session, system, user_id)
        except Invalid as error:
            raise _refusal(error) from None
        except Forbidden as error:  # its directory or provider decides the role
            raise CommandError(str(error)) from None
        except NotFound:  # removed meanwhile
            raise CommandError(missing) from None
    # Only after the commit: success is reported for a change that really happened.
    print(_report(command, address, change, role))


def _enable_local_login(database: Database) -> None:
    """Turn sign-in with local passwords back on, audited, as the system: the way back in when it is
    off and the identity provider is down (design of sign-in through LDAP and OpenID Connect, S7)."""
    with database.session() as session:
        changed = sign_in_settings.set_local_enabled(session, users_admin.SYSTEM, True, ip=None)
    print("Sign-in with local passwords is on again." if changed
          else "Sign-in with local passwords is on already; nothing was changed.")


def _reset_pool(database: Database) -> None:
    """PostgreSQL's pool back to its defaults (plan 56; review I5): the way back when it was set so that Flowyard
    cannot be used. A running Flowyard takes it at its next start."""
    with database.session() as session:
        changed = db_pool.reset(session, users_admin.SYSTEM)
    print("The connection pool is back to its defaults; restart Flowyard to use them." if changed
          else "The connection pool has its defaults already; nothing was changed.")


def _key_source(settings: Settings) -> str:
    """Where load_settings() took the encryption key from."""
    if os.environ.get("FLOWYARD_ENCRYPTION_KEY", "").strip():
        return "FLOWYARD_ENCRYPTION_KEY"
    return f"the file {settings.data_dir / 'encryption_key'}"


def _forget_encryption_key(settings: Settings, discard: bool) -> None:
    """Without --discard-secrets only explain; with it, delete the values the configured key
    cannot decrypt and make that key the instance's key (instance_settings.forget_encryption_key)."""
    key_id = SecretBox.key_id(settings.encryption_key)
    configured = f"the configured key (key id {key_id}, from {_key_source(settings)})"
    nothing_to_forget = f"Nothing to forget: {configured} is the one this instance uses. Nothing was changed."
    with Database(settings.database_url) as database:
        # Read before migrating: a refusal leaves the schema as it is.
        recorded, encrypted = instance_settings.encryption_key_status(database)
        if recorded is None:
            print("No encryption key is recorded yet; the server records the configured one on its first start. "
                  "Nothing was changed.")
            return
        if recorded == key_id:
            print(nothing_to_forget)
            return
        if not discard:
            if not encrypted:
                print(f"Nothing is encrypted with the old key (key id {recorded}), so nothing would be lost: the "
                      f"server takes {configured} over by itself on its next start. Nothing was changed.")
                return
            raise CommandError(
                f"Refusing without --discard-secrets: {encrypted} encrypted value(s) (passwords and other secrets "
                f"stored in Flowyard) were written with the old key (key id {recorded}), and {configured} cannot "
                f"decrypt them. Restore the old key if you still can. If it is lost for good, "
                f"{instance_settings.FORGET_KEY_COMMAND} deletes them and makes the configured key the instance's "
                "key; run it with the same FLOWYARD_ENCRYPTION_KEY and FLOWYARD_DATA_DIR as the server.")
        upgrade_to_head(settings.database_url)
        discarded = instance_settings.forget_encryption_key(database, settings.encryption_key)
    if discarded is None:  # a start with the configured key, or another forget, came first
        print(nothing_to_forget)
        return
    print(f"Discarded {discarded} encrypted value(s) that only the old key (key id {recorded}) could decrypt; "
          f"the instance now uses {configured}. Enter those secrets again in Flowyard.")


def _answers(settings: Settings) -> str | None:
    """The address of the server with these settings, when it runs on this machine."""
    host = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host
    if ":" in host:  # IPv6
        host = f"[{host}]"
    address = f"http://{host}:{settings.port}"
    try:  # never through a proxy of the environment
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{address}/healthz", timeout=3) as answer:
            said = answer.read(1000)
    except urllib.error.HTTPError as error:  # it runs, without its database
        said = error.read(1000)
    except (OSError, ValueError, http.client.HTTPException):  # nobody, or something that is no web server
        return None
    return address if b'"database"' in said else None


def _new_key(settings: Settings) -> str:
    """The key to change to: made here, or given in FLOWYARD_NEW_ENCRYPTION_KEY."""
    given = os.environ.get("FLOWYARD_NEW_ENCRYPTION_KEY", "").strip()
    if given == settings.encryption_key:
        raise CommandError("FLOWYARD_NEW_ENCRYPTION_KEY is the same key as the one in use. Nothing was changed.")
    if given:
        return valid_encryption_key(given, "FLOWYARD_NEW_ENCRYPTION_KEY")
    if _key_source(settings) == "FLOWYARD_ENCRYPTION_KEY":
        raise CommandError("The key comes from FLOWYARD_ENCRYPTION_KEY, which only you can change: put the new one into "
                           "FLOWYARD_NEW_ENCRYPTION_KEY (openssl rand -base64 32 | tr '+/' '-_' makes one) and run this "
                           "again. Nothing was changed.")
    return Fernet.generate_key().decode()


def _change_encryption_key(settings: Settings, yes: bool, backup_first: bool) -> None:
    """Everything that is encrypted is written with a new key; the one before stays beside it (key_change)."""
    configured, key_file = settings.encryption_key, settings.data_dir / "encryption_key"
    configured_id = SecretBox.key_id(configured)
    in_a_file = _key_source(settings) != "FLOWYARD_ENCRYPTION_KEY"
    with Database(settings.database_url) as database:
        recorded, _held = instance_settings.encryption_key_status(database)
        if recorded is None:
            print("No encryption key is recorded yet; the server records the configured one on its first start. "
                  "Nothing was changed.")
            return
        # a change that broke off: the configured key is the new one already, and the database has what the one before wrote;
        # unless that one is kept beside it, the configured key is simply another
        begun = recorded != configured_id
        if begun and recorded not in key_change.kept_keys(settings.data_dir):
            raise CommandError(f"The configured key (key id {configured_id}, from {_key_source(settings)}) is not the "
                               f"one this instance uses (key id {recorded}): run this with that one. Nothing was changed.")
        new = configured if begun else _new_key(settings)
        if not yes:
            raise CommandError("This makes a new encryption key and writes every stored secret with it; nobody has to enter "
                               "anything again. Stop Flowyard first, every server of this instance, then run this again "
                               "with --yes. (The database is backed up before.)")
        if (address := _answers(settings)) is not None:
            raise CommandError(f"Flowyard still runs at {address}: it would go on with the old key. Stop it first. "
                               "Nothing was changed.")
        if backup_first:
            try:
                made = backups.make(settings, database, kind="before-key-change")
            except backups.BackupFailed as error:
                raise CommandError(f"{error} Nothing was changed. (--no-backup-first goes on without a backup.)") from None
            print(f"Backup made: {made.path}")
        upgrade_to_head(settings.database_url)
        if in_a_file and not begun:
            key_change.put_in_its_file(key_file, new, configured)
        try:
            done, unread = instance_settings.check_encryption_key(database, new, key_file, before=configured)
        except BaseException as error:
            if not in_a_file:
                raise
            not_yet = (f"The new key is in {key_file}, but what is stored is not written with it yet: run this again, or "
                       "start Flowyard, which does it.")
            if isinstance(error, SQLAlchemyError):
                raise CommandError(f"Database error: {database_error_text(error)}. {not_yet}") from None
            print(not_yet, file=sys.stderr)
            raise
    print(f"{done} stored value(s) are encrypted with the new key (key id {SecretBox.key_id(new)}) now.")
    if unread:
        print(f"{unread} value(s) could not be read with the key before either and stay as they are: enter those again.")
    kept = f"{key_file}.{recorded}"
    if in_a_file:
        print(f"The key before is kept in {kept}: backups made so far are restored with it. Other servers of this instance "
              "need both files too.")
    else:
        print("Set FLOWYARD_ENCRYPTION_KEY to the new key, for every server of this instance. Keep the one before for the "
              f"backups made so far: they are restored with it in {kept}.")
    print("Did somebody see the key before, and maybe the database or a backup too? Then change the passwords and tokens "
          "that are in it as well. Start Flowyard again.")


def _backup(settings: Settings) -> None:
    """A backup now, into the folder Settings → Tasks names (plan 30)."""
    try:
        with Database(settings.database_url) as database:
            made = backups.make(settings, database, kind="manual")
    except backups.BackupFailed as error:
        raise CommandError(str(error)) from None
    print(f"Backup made: {made.path}")


def _backups(settings: Settings) -> None:
    with Database(settings.database_url) as database, database.session() as db:
        folder = backups.folder_of(settings.data_dir, backups.schedule(db))
    found = backups.listing(folder)
    print(f"Backups in {folder}:" if found else f"No backups in {folder}.")
    for one in found:
        print(f"  {one.name}  {one.meta.get('made_at', '')}  {one.meta.get('kind', '')}  {one.meta.get('size', 0)} B")


def _restore(settings: Settings, path: str, yes: bool, backup_first: bool) -> None:
    """The backup (or its downloaded .tar) into the database (plan 30): with the server stopped; what is there is
    backed up first, unless it cannot be read any more (--no-backup-first; review M3)."""
    if not yes:
        raise CommandError("A restore replaces everything in the database with the backup. Stop Flowyard first, "
                           "then run this again with --yes. (What is there now is backed up before the restore.)")
    try:
        before = backups.restore(settings, Path(path).resolve(), backup_first=backup_first)
    except backups.BackupFailed as error:
        hint = "" if not backup_first or error.key != backups.UNREADABLE else \
            " If the database is damaged for good, run this again with --no-backup-first."
        raise CommandError(str(error) + hint) from None
    upgrade_to_head(settings.database_url)
    with Database(settings.database_url) as database:
        backups.record_restore(database, {"name": Path(path).name, "at": utcnow().isoformat(), "outcome": "ok"})
    kept = f"What was there before is in {before.path}." if before else "Nothing was backed up before it."
    print(f"Restored {Path(path).name}. {kept} Start Flowyard again.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Flowyard maintenance.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("migrate", help="bring the database to the newest schema")
    for name, listed in (("create-admin", {"help": "create the first admin"}), ("create-owner", {})):  # its older name
        first = commands.add_parser(name, **listed)
        first.add_argument("--email", required=True)
        first.add_argument("--name", required=True)
    reset = commands.add_parser("reset-password", help="set a new password for an account")
    reset.add_argument("--email", required=True)
    forget = commands.add_parser("forget-encryption-key",
                                 help="last resort after losing the encryption key: delete the secrets it "
                                      "encrypted and use the configured key")
    forget.add_argument("--discard-secrets", action="store_true",
                        help="really delete the secrets the configured key cannot decrypt")
    change = commands.add_parser("change-encryption-key",
                                 help="make a new encryption key and write every stored secret with it (stop Flowyard first)")
    change.add_argument("--yes", action="store_true", help="really change it")
    change.add_argument("--no-backup-first", action="store_true", help="do not back the database up first")
    commands.add_parser("users", help="list the accounts")
    commands.add_parser("backup", help="back the database up now")
    commands.add_parser("backups", help="list the backups")
    restoring = commands.add_parser("restore", help="restore the database from a backup (stop Flowyard first)")
    restoring.add_argument("path", help="the backup file (its .json beside it), or the .tar Settings downloads")
    restoring.add_argument("--yes", action="store_true", help="really replace the database with the backup")
    restoring.add_argument("--no-backup-first", action="store_true",
                           help="do not back up what is there first (a database that cannot be read any more)")
    commands.add_parser("enable-local-login",
                        help="turn sign-in with local passwords back on (when the identity provider is down)")
    commands.add_parser("reset-pool", help="put PostgreSQL's connection pool back to its defaults (Settings → Database)")
    for name, text in (("disable", "disable an account and sign it out everywhere"),
                       ("enable", "let a disabled account sign in again"),
                       ("set-role", "give an account another role (signs it out everywhere)"),
                       ("revoke-sessions", "sign an account out everywhere")):
        account = commands.add_parser(name, help=text)
        account.add_argument("--email", required=True)
        if name == "set-role":
            account.add_argument("--role", required=True, choices=INSTANCE_ROLES)
    return parser


def _run(database: Database, args: argparse.Namespace) -> None:
    """A command that works on the migrated database."""
    if args.command in ("create-admin", "create-owner"):
        _create_admin(database, args.email, args.name)
    elif args.command == "reset-password":
        _reset_password(database, args.email)
    elif args.command == "users":
        _users(database)
    elif args.command == "enable-local-login":
        _enable_local_login(database)
    elif args.command == "reset-pool":
        _reset_pool(database)
    else:
        _change_account(database, args.command, args.email, getattr(args, "role", None))


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    os.umask(0o077)
    try:
        settings = load_settings()
        if not settings.database_chosen:  # plan 27: never an SQLite of its own making
            raise ConfigError("Choose the database first: open Flowyard in a browser, or set FLOWYARD_DATABASE_URL.")
        if args.command == "migrate":
            backups.before_migration(settings)  # plan 31: a database with data, once per starting revision
            _migrate(settings.database_url)
            return 0
        if args.command == "restore":  # the backup's schema first, then migrated
            _restore(settings, args.path, args.yes, not args.no_backup_first)
            return 0
        if args.command == "forget-encryption-key":  # migrates only once it is sure to change something
            _forget_encryption_key(settings, args.discard_secrets)
            return 0
        if args.command == "change-encryption-key":
            _change_encryption_key(settings, args.yes, not args.no_backup_first)
            return 0
        backups.before_migration(settings)
        upgrade_to_head(settings.database_url)
        if args.command == "backup":
            _backup(settings)
            return 0
        if args.command == "backups":
            _backups(settings)
            return 0
        with Database(settings.database_url) as database:
            _run(database, args)
    except (ConfigError, DatabaseTooNew, CommandError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except SQLAlchemyError as error:
        print(f"Database error: {database_error_text(error)} (nothing was changed)", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl-C, e.g. at a password prompt
        print("\nInterrupted.", file=sys.stderr)  # the cursor may still stand after "Password: "
        return 130  # the usual exit code after Ctrl-C (128 + SIGINT)
    except EOFError:  # end of input at a password prompt: Ctrl-D, or a closed stdin in a script
        print("\nNo password given; nothing was changed.", file=sys.stderr)  # cursor after "Password: "
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
