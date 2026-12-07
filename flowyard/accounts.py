# SPDX-License-Identifier: AGPL-3.0-or-later
"""User accounts: passwords, e-mail addresses, local sign-in and the first admin (with the
personal project every account has)."""
from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import audit, projects
from .i18n_keys import N_
from .login_throttle import LoginThrottle
from .models import Setting, User, utcnow
from .text_keys import has_control_characters

# A row with this key exists once the first admin has been created; inserting it in the
# same transaction as the admin makes two simultaneous setups end with one first admin.
SETUP_DONE_KEY = "setup_done"

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
MAX_EMAIL_LENGTH = 320
MAX_NAME_LENGTH = 200

# argon2id with the library's recommended parameters; they are stored in every hash, so
# raising them later only makes needs_rehash() true for older hashes.
_HASHER = PasswordHasher()
_DUMMY_HASH: str | None = None


def normalize_email(email: str) -> str:
    """The form an e-mail address is stored and compared in."""
    return email.strip().lower()


def login_address(email: str) -> str:
    """What a sign-in attempt is counted and looked up by: the normalized address, cut to the
    longest possible address, so a megabyte of 'email' cannot become a throttle key."""
    return normalize_email(email)[:MAX_EMAIL_LENGTH]


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _HASHER.hash("flowyard dummy password")
    return _DUMMY_HASH


def verify_password(password: str, stored: str | None) -> bool:
    """True when the password matches the stored hash.

    Without a stored hash (unknown account, account without a password) the same costly
    check runs against a dummy hash, so the answer takes as long as for a real account."""
    try:
        if stored is None:
            _HASHER.verify(_dummy_hash(), password + "\x00no account")
            return False
        return _HASHER.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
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


def email_problem(email: str) -> str | None:
    """None for a plausible address, otherwise a translation key (the real check is the mail)."""
    local, _, domain = normalize_email(email).partition("@")
    if (not local or "." not in domain or " " in email.strip() or len(email.strip()) > MAX_EMAIL_LENGTH
            or has_control_characters(email)):
        return N_("Enter a valid email address.")
    return None


def name_problem(name: str) -> str | None:
    if not name.strip():
        return N_("Enter a name.")
    if len(name.strip()) > MAX_NAME_LENGTH:
        return N_("The name can have at most {max} characters.")
    if has_control_characters(name):
        return N_("The name contains characters that are not allowed.")
    return None


class SetupAlreadyDone(Exception):
    """The first admin exists already."""


def needs_setup(db: Session) -> bool:
    if db.get(Setting, SETUP_DONE_KEY) is not None:
        return False
    return not db.scalar(select(exists().where(User.id.is_not(None))))


def create_first_admin(db: Session, *, email: str, name: str, password: str, language: str | None) -> User:
    """Create the instance's first admin and their personal project. Raises ValueError
    (translation key) for bad input and SetupAlreadyDone when an owner exists, also when another
    request just created one."""
    for problem in (email_problem(email), password_problem(password), name_problem(name)):
        if problem:
            raise ValueError(problem)
    if not needs_setup(db):
        raise SetupAlreadyDone()
    try:
        db.add(Setting(key=SETUP_DONE_KEY, value=utcnow().isoformat()))
        db.flush()
    except IntegrityError:
        raise SetupAlreadyDone() from None
    owner = User(email=normalize_email(email), name=name.strip(), password_hash=hash_password(password),
                 instance_role="admin", auth_source="local", language=language)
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


def confirm_password(throttle: LoginThrottle, user: User, password: str, ip: str) -> bool | None:
    """Whether a signed-in local account typed its own password (changing it, making a key of its own): True, False,
    or None when the brake refuses the attempt. Counted with the same key as signing in with it, so guessing with a
    stolen session is limited like sign-in."""
    key = throttle_key("local", user.email)
    if not throttle.begin(ip, key):  # counts the attempt as failed until it is right
        return None
    if not verify_password(password, user.password_hash):
        return False
    throttle.succeeded(ip, key)
    return True


def authenticate(db: Session, throttle: LoginThrottle, *, email: str, password: str, ip: str) -> User | None:
    """The user for a correct e-mail and password, otherwise None; SignInThrottled when the
    limits refuse the attempt.

    Every outcome is audited (never with the password). The attempt is counted before the
    password check (LoginThrottle.begin) and taken back when it is right. The password check
    runs also for unknown, disabled and directory accounts, so the time taken does not reveal them."""
    address = login_address(email)
    # Only something that looks like an address is written to the audit log: people do type
    # their password into the e-mail field.
    typed = address if email_problem(address) is None else None
    key = throttle_key("local", address)
    if not throttle.begin(ip, key):
        audit.record(db, "user.login_throttled", actor_email=typed, ip=ip)
        raise SignInThrottled()
    # An address with control characters can belong to nobody; it is not even looked up.
    user = None if has_control_characters(address) else db.scalar(select(User).where(User.email == address))
    stored = user.password_hash if user is not None and user.auth_source == "local" else None
    correct = verify_password(password, stored)
    reason = ("unknown_account" if user is None else "not_local" if user.auth_source != "local"
              else "disabled" if user.disabled else None if correct else "wrong_password")
    if reason:  # begin() has counted the attempt as failed already
        audit.record(db, "user.login_failed", actor=user, actor_email=typed, ip=ip,
                     details={"reason": reason})
        return None
    throttle.succeeded(ip, key)
    user.last_login_at = utcnow()
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    audit.record(db, "user.login", actor=user, ip=ip)
    return user
