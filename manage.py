# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maintenance from the command line.

What it is for: things that must work without signing in - preparing the database, the
first admin on a server without a browser, a forgotten password.

    python manage.py migrate                                     bring the database to the newest schema
    python manage.py create-admin --email EMAIL --name NAME      create the first admin (create-owner: the old name)
    python manage.py reset-password --email EMAIL                set a new password (signs the user out everywhere)
    python manage.py users                                       list the accounts
    python manage.py disable --email EMAIL                       disable an account (signs it out everywhere)
    python manage.py enable --email EMAIL                        let a disabled account sign in again
    python manage.py set-role --email EMAIL --role ROLE          admin or member (signs the user out everywhere)
    python manage.py revoke-sessions --email EMAIL               sign an account out everywhere
    python manage.py forget-encryption-key [--discard-secrets]   last resort after losing the encryption key:
                                                                 delete what it encrypted, use the configured key
    python manage.py backup                                      back the database up now (Settings → Tasks's folder)
    python manage.py backups                                     list the backups
    python manage.py restore FILE --yes                          restore a backup or its downloaded .tar (stop
                                                                 Flowyard first; what is there is backed up before,
                                                                 unless --no-backup-first)

Passwords are typed interactively, or taken from FLOWYARD_ADMIN_PASSWORD (or the older
FLOWYARD_OWNER_PASSWORD) and FLOWYARD_NEW_PASSWORD (for scripts). Whoever can run this script can read the database
anyway, so it needs no other permission.

The account commands act as the system through flowyard.users_admin: an admin of the instance
that is no account, but the instance always keeps an active local admin with a password. Team
projects a disabled account was the last owner of stay without an owner, for an admin to appoint
one. Their audit events name "manage.py".
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from flowyard import accounts, audit, backups, db_pool, instance_settings, password_links, users_admin, web_sessions
from flowyard.auth import settings as sign_in_settings
from flowyard.config import ConfigError, Settings, load_settings
from flowyard.db import Database, database_error_text
from flowyard.dbmigrate import DatabaseTooNew, current_revision, upgrade_to_head
from flowyard.i18n import translate_with
from flowyard.models import INSTANCE_ROLES, User
from flowyard.projects import Invalid, NotFound
from flowyard.secret_box import SecretBox


class CommandError(Exception):
    """A problem to report on one line (no traceback)."""


def _password(variable: str) -> str:
    from_env = os.environ.get(variable)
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
    variable = "FLOWYARD_ADMIN_PASSWORD" if "FLOWYARD_ADMIN_PASSWORD" in os.environ else "FLOWYARD_OWNER_PASSWORD"
    password = _password(variable)
    exists_already = "An admin exists already; sign in, or use reset-password."
    try:
        with database.session() as session:
            try:
                owner = accounts.create_first_admin(session, email=email, name=name, password=password,
                                                    language=None)
            except accounts.SetupAlreadyDone:
                raise CommandError(exists_already) from None
            except ValueError as problem:
                raise CommandError(_english(str(problem))) from None
            address = owner.email
    except IntegrityError:  # another setup won the race at commit time
        raise CommandError(exists_already) from None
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
        # By id and address: after a delete SQLite gives the highest id to the next account, so
        # the id alone could find another account created while the administrator typed.
        user = session.scalar(select(User).where(User.id == user_id, User.email == address))
        if user is None:
            raise CommandError(f"The account {address} was removed meanwhile; nothing was changed.")
        user.password_hash = password_hash
        password_links.forget_links(session, user.id)  # an invitation or reset link no longer sets it
        signed_out = web_sessions.revoke_user_sessions(session, user.id)
        audit.record(session, "user.password_reset_cli", target_type="user", target_id=user.id)
    print(f"Password of {address} changed; {signed_out} session(s) ended.")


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
    database = Database(settings.database_url)
    try:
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
    finally:
        database.dispose()
    if discarded is None:  # a start with the configured key, or another forget, came first
        print(nothing_to_forget)
        return
    print(f"Discarded {discarded} encrypted value(s) that only the old key (key id {recorded}) could decrypt; "
          f"the instance now uses {configured}. Enter those secrets again in Flowyard.")


def _backup(settings: Settings) -> None:
    """A backup now, into the folder Settings → Tasks names (plan 30)."""
    database = Database(settings.database_url)
    try:
        made = backups.make(settings, database, kind="manual")
    except backups.BackupFailed as error:
        raise CommandError(str(error)) from None
    finally:
        database.dispose()
    print(f"Backup made: {made.path}")


def _backups(settings: Settings) -> None:
    database = Database(settings.database_url)
    try:
        with database.session() as db:
            folder = backups.folder_of(settings.data_dir, backups.schedule(db))
    finally:
        database.dispose()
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
    kept = f"What was there before is in {before.path}." if before else "Nothing was backed up before it."
    print(f"Restored {Path(path).name}. {kept} Start Flowyard again.")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Flowyard maintenance.")
    # COMMAND: the help lists the commands with a help text only, so the old name create-owner stays out.
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("migrate", help="bring the database to the newest schema")
    for name, text in (("create-admin", "create the first admin"), ("create-owner", None)):
        first = commands.add_parser(name, help=text) if text else commands.add_parser(name)  # create-owner: hidden
        first.add_argument("--email", required=True)
        first.add_argument("--name", required=True)
    reset = commands.add_parser("reset-password", help="set a new password for an account")
    reset.add_argument("--email", required=True)
    forget = commands.add_parser("forget-encryption-key",
                                 help="last resort after losing the encryption key: delete the secrets it "
                                      "encrypted and use the configured key")
    forget.add_argument("--discard-secrets", action="store_true",
                        help="really delete the secrets the configured key cannot decrypt")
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
        if args.command == "create-owner":
            print("create-owner is called create-admin now; the instance knows admins and members.", file=sys.stderr)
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
        backups.before_migration(settings)
        upgrade_to_head(settings.database_url)
        if args.command == "backup":
            _backup(settings)
            return 0
        if args.command == "backups":
            _backups(settings)
            return 0
        database = Database(settings.database_url)
        try:
            _run(database, args)
        finally:
            database.dispose()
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
