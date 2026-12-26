# SPDX-License-Identifier: AGPL-3.0-or-later
"""User accounts: passwords, e-mail addresses, local sign-in and the first admin (with the
personal project every account has)."""
from __future__ import annotations

import functools
import threading
import unicodedata
from collections.abc import Callable

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from . import audit, instance_settings, projects, strict_json, web_sessions
from .db import WAYS_OF_SIGNING_IN, added, begin_writing, hold
from .i18n_keys import N_
from .login_throttle import LoginThrottle
from .models import ADMIN_ROLES, Setting, User, utcnow
from .text_keys import has_control_characters

# A row with this key exists once the first admin has been created; inserting it in the
# same transaction as the admin makes two simultaneous setups end with one first admin.
SETUP_DONE_KEY = "setup_done"

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
MAX_EMAIL_LENGTH = 320
MAX_NAME_LENGTH = 200
JOINERS = "\u200c\u200d"  # invisible, and part of names in Persian and of emoji

# argon2id with the library's recommended parameters; they are stored in every hash, so
# raising them later only makes needs_rehash() true for older hashes.
_HASHER = PasswordHasher()
# Each hash takes 64 MB while it is made or checked: forty strangers at the sign-in page at once took 2.6 GB, more than
# many a server has. The others wait for their turn, a tenth of a second each (audit of 24. 12. 2026).
_AT_ONCE = threading.BoundedSemaphore(4)

# What a chat or a web page leaves round a copied address: blanks of every kind and marks nobody sees.
_ROUND_IT = "".join(char for char in map(chr, range(0x10000)) if unicodedata.category(char) in ("Cf", "Zs", "Zl", "Zp"))


def normalize_email(email: str) -> str:
    """The form an e-mail address is stored and compared in."""
    return email.strip().strip(_ROUND_IT).strip().lower()


def _unseen(char: str) -> bool:
    return unicodedata.category(char) == "Cf" and char not in JOINERS


def seen(name: str) -> str:
    """A name from elsewhere in one line, without the marks nobody sees."""
    return " ".join("".join(char for char in strict_json.whole(name) if not _unseen(char)).split())


def login_address(email: str) -> str:
    """What a sign-in attempt is counted and looked up by: the normalized address, cut to the
    longest possible address, so a megabyte of 'email' cannot become a throttle key."""
    return normalize_email(email)[:MAX_EMAIL_LENGTH]


def address_of(typed: str) -> str | None:
    """What may stand in the audit for what was typed as a name: an e-mail address, else nothing (people do type their
    password into that field, and it must never be stored; review of plan 05, I2)."""
    address = login_address(typed)
    return address if email_problem(address) is None else None


def hash_password(password: str) -> str:
    with _AT_ONCE:
        return _HASHER.hash(password)


@functools.cache
def _dummy_hash() -> str:
    return hash_password("flowyard dummy password")


def verify_password(password: str, stored: str | None) -> bool:
    """True when the password matches the stored hash.

    Without a stored hash (unknown account, account without a password) the same costly
    check runs against a dummy hash, so the answer takes as long as for a real account."""
    known = stored if stored is not None else _dummy_hash()
    try:
        with _AT_ONCE:
            return _HASHER.verify(known, password if stored is not None else password + "\x00no account")
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(stored: str) -> bool:
    try:
        return _HASHER.check_needs_rehash(stored)
    except InvalidHashError:
        return True


def password_problem(password: str) -> str | None:
    """None for an acceptable password, otherwise a translation key that explains why not."""
    if len(password) < MIN_PASSWORD_LENGTH:
        return N_("Password must have at least {min} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        return N_("Password is too long.")
    return None


def password_problems(password: str) -> list[projects.FieldProblem]:
    """password_problem() at the field "password"."""
    problem = password_problem(password)
    if problem is None:
        return []
    return [projects.FieldProblem("password", problem, {"min": MIN_PASSWORD_LENGTH} if "{min}" in problem else {})]


def email_problem(email: str) -> str | None:
    """None for a plausible address, otherwise a translation key (the real check is the mail)."""
    address = normalize_email(email)
    local, _, domain = address.partition("@")
    # a character inside it that nobody sees made an account nobody could sign in to (audit of 24. 12. 2026)
    if not local or "." not in domain or " " in address or len(address) > MAX_EMAIL_LENGTH \
            or not address.isprintable() or has_control_characters(email):
        return N_("Enter a valid email address.")
    return None


def name_problem(name: str) -> str | None:
    if not name.strip():
        return N_("Enter a name.")
    if len(name.strip()) > MAX_NAME_LENGTH:
        return N_("The name can have at most {max} characters.")
    if has_control_characters(name) or any(_unseen(char) for char in name):
        return N_("The name contains characters that are not allowed.")
    return None


def locked(db: Session, user_id: int) -> User | None:
    """The account, locked until the transaction ends and read again; None when it is gone. FOR NO KEY UPDATE: a row that
    refers to the account, a new session or key, needs FOR KEY SHARE only and does not wait."""
    begin_writing(db)
    return db.scalar(select(User).where(User.id == user_id).with_for_update(key_share=True)
                     .execution_options(populate_existing=True))


def still_theirs(db: Session, user: User, session_id: str | None) -> bool:
    """The account locked and read again once its password was found right (confirm_password): whether nobody gave it
    another one, turned it off or signed it out meanwhile. Only then is what they asked for with it written."""
    checked = user.password_hash  # before it is read again: the hash the password was checked against
    fresh = locked(db, user.id)
    return fresh is not None and not fresh.disabled and fresh.password_hash == checked \
        and web_sessions.goes_on(db, session_id)


class SetupAlreadyDone(Exception):
    """The first admin exists already."""


def needs_setup(db: Session) -> bool:
    if db.get(Setting, SETUP_DONE_KEY) is not None:
        return False
    return not db.scalar(select(exists().where(User.id.is_not(None))))


def create_first_admin(db: Session, *, email: str, name: str, password: str) -> User:
    """Create the instance's first admin and their personal project. Raises ValueError
    (translation key) for bad input and SetupAlreadyDone when an owner exists, also when another
    request just created one."""
    for problem in (email_problem(email), password_problem(password), name_problem(name)):
        if problem:
            raise ValueError(problem)
    if not needs_setup(db) or not added(db, Setting(key=SETUP_DONE_KEY, value=utcnow().isoformat())):
        raise SetupAlreadyDone()
    owner = User(email=normalize_email(email), name=name.strip(), password_hash=hash_password(password),
                 instance_role="admin", auth_source="local")
    db.add(owner)
    db.flush()
    audit.record(db, "user.created", actor=owner, target_type="user", target_id=owner.id,
                 details={"role": "admin", "via": "setup"})
    projects.ensure_personal_project(db, owner)
    return owner


class SignInThrottled(Exception):
    """Too many failed sign-ins: the attempt was refused without checking the password."""


def throttle_key(source: str, name: str) -> str:
    """The brake's key of a name: the source first (local:<address>, ldap:<name>), so a local account
    and a directory name that look alike count apart (design of sign-in through LDAP, S7)."""
    return f"{source}:{name}"


def confirm_password(db: Session, throttle: LoginThrottle, user: User, password: str, ip: str) -> bool | None:
    """Whether a signed-in local account typed its own password (changing it, making a key of its own): True, False,
    or None when the brake refuses the attempt. Counted with the same key as signing in with it, so guessing with a
    stolen session is limited like sign-in, and a wrong one is recorded. Commits what the session holds."""
    key = throttle_key("local", user.email)
    if not throttle.begin(ip, key):  # counts the attempt as failed until it is right
        return None
    db.commit()  # the connection goes back to the pool while the password is checked
    if not verify_password(password, user.password_hash):
        audit.record(db, "user.password_refused", actor=user, target_type="user", target_id=user.id, ip=ip)
        db.commit()
        return False
    throttle.succeeded(ip, key)
    return True


def _refusal(db: Session, user: User | None, stored: str | None, correct: bool) -> str | None:
    """Why the audit says that the account may not sign in, None when it may; `stored`: the hash the password was checked
    against."""
    if user is None:
        return "unknown_account"
    if user.auth_source != "local":
        return "not_local"
    if user.disabled:
        return "disabled"
    if not correct:
        return "wrong_password"
    if user.password_hash != stored:
        return "changed_meanwhile"
    if user.instance_role not in ADMIN_ROLES and not instance_settings.local_sign_in_enabled(db):
        return "local_sign_in_off"
    return None


def authenticate(db: Session, throttle: LoginThrottle, *, email: str, password: str, ip: str,
                 let_through: Callable[[], None] | None = None) -> User | None:
    """The user for a correct e-mail and password, locked until the caller commits, otherwise None;
    SignInThrottled when the limits refuse the attempt. `let_through`: what else takes its time once
    the brake let the attempt through.

    Every other outcome is audited (never with the password). The attempt is counted before the
    password check (LoginThrottle.begin) and taken back when it is right. The password check
    runs also for unknown, disabled and directory accounts, so the time taken does not reveal them.
    After it the account and the switch of local sign-in are read again (an admin signs in with it off
    too, at /login?local=1): a new password, a disable or the switch ends the sessions that are there,
    and the one of a sign-in under way came a moment later and stayed (audit of 24. 12. 2026)."""
    address = login_address(email)
    key = throttle_key("local", address)
    if not throttle.begin(ip, key):
        raise SignInThrottled()
    if let_through is not None:
        let_through()
    # An address with control characters can belong to nobody; it is not even looked up.
    user = None if has_control_characters(address) else db.scalar(select(User).where(User.email == address))
    stored = user.password_hash if user is not None and user.auth_source == "local" else None
    db.commit()  # nothing is written yet: the connection goes back to the pool while the password is checked
    correct = verify_password(password, stored)
    anew = hash_password(password) if correct and needs_rehash(stored) else None
    if correct:
        user_id = user.id
        hold(db, WAYS_OF_SIGNING_IN, shared=True)
        user = locked(db, user_id)
    if reason := _refusal(db, user, stored, correct):  # begin() has counted the attempt as failed already
        audit.record(db, "user.login_failed", actor=user, actor_email=address_of(email), ip=ip,
                     details={"reason": reason})
        return None
    throttle.succeeded(ip, key)
    user.last_login_at = utcnow()
    if anew is not None:
        user.password_hash = anew
    audit.record(db, "user.login", actor=user, ip=ip)
    return user
