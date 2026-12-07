# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in through an LDAP directory (design of sign-in through LDAP and OpenID Connect, S1, S5,
S8; plan 05, Task 3). Adapted from the prototype's spike/flowyard_spike/ldap_auth.py (Flowyard's
own code).

- A Directory finds a person by what they typed (the user filter, filled with the escaped name;
  exactly one entry, else nobody), binds as that entry with their password, and lists the
  normalized DNs of their groups (the group filter with {dn} and {username}, where {username} is
  the entry's uid when it has one: the typed text may be an e-mail, which finds no memberUid group,
  and the sync would then take every membership away).
- Ldap3Directory talks to a server through ldap3: LDAPS or StartTLS before any bind, certificates
  checked unless turned off, 5 s to connect and to answer. Whatever keeps it from answering - no
  connection, TLS, a service account that cannot bind, a failed search - is Unavailable, which the
  sign-in page says as a wrong password (S5.3); the detail goes to the log only. A failed group
  search is never "no groups" (S5.2).
- DemoDirectory (FLOWYARD_LDAP_DEMO_FILE, S8) reads people and their groups from a JSON file, for
  trying LDAP out without a server; the app warns at start while it is set.
- authenticate() turns a successful bind into the account through flowyard.auth.external
  (S3-S6); test_connection() lets an admin see what the directory says about a person, without
  their password and without signing anybody in.
"""
from __future__ import annotations

import dataclasses
import hmac
import json
import logging
import secrets
import ssl
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from ldap3 import BASE, MOCK_SYNC, NONE, SUBTREE, SYNC, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException
from ldap3.utils.conv import escape_filter_chars
from sqlalchemy.orm import Session

from .. import accounts

from ..i18n import N_
from ..models import User
from . import external, settings
from ..text_keys import has_control_characters
from .checks import ldap_address, normalize_dn

if TYPE_CHECKING:
    from ..config import Settings
    from ..secret_box import SecretBox

TIMEOUT = 5  # seconds to connect and to wait for an answer (Review Focus 4)
MAX_USERNAME = 256
NO_SUCH_OBJECT = 32  # an entry read by its DN that is not there (plan 47)
USER_SEARCH_OK = (0, 4)  # success, sizeLimitExceeded (more than one entry: told apart by the count)
GROUP_SEARCH_OK = (0,)  # a group list cut at a size limit is no list (review of plan 05, M5)
NOBODY = "cn=flowyard-nobody"  # the DN an unknown name binds as, so it takes the time of a wrong password
NOBODY_FOUND = N_("Nobody in the directory matches this name.")
MORE_THAN_ONE = N_("More than one person in the directory matches this name.")

log = logging.getLogger("flowyard.auth.ldap")


class Unavailable(Exception):
    """The directory did not answer as it should; the message is for the log and for an admin."""


class WrongPassword(Exception):
    """The password is empty or the directory refused it."""


class Ambiguous(Exception):
    """More than one entry matches the name."""


class Throttled(Exception):
    """The brake refused the account the name found (admit() said no)."""


@dataclasses.dataclass(frozen=True)
class Entry:
    """A person of the directory: the DN as the directory gave it, the e-mail and name attributes,
    and the name {username} stands for in the group filter (the uid, else what was typed)."""

    dn: str
    email: str | None
    name: str | None
    username: str


class Directory(Protocol):
    def find_user(self, username: str) -> Entry | None:
        """The one entry of the name; None when none matches, Ambiguous when more do."""

    def bind_as(self, entry: Entry, password: str) -> bool:
        """Whether the password is the entry's."""

    def groups_of(self, entry: Entry) -> list[str]:
        """The normalized DNs of the entry's groups."""

    def exists(self, dn: str) -> bool:
        """Whether the directory still has the entry as one who may sign in (plan 47); Unavailable when it cannot
        be asked."""


def _first(entry: Any, attribute: str) -> str | None:
    """The first value of an attribute, its name in any case."""
    found = entry.entry_attributes_as_dict
    values = found.get(attribute)
    if values is None:
        values = next((value for key, value in found.items() if key.lower() == attribute.lower()), None)
    if not values:
        return None
    value = values[0] if isinstance(values, (list, tuple)) else values
    return str(value).strip() or None


def _normalized(dns: list[str]) -> list[str]:
    found = []
    for dn in dns:
        try:
            found.append(normalize_dn(dn))
        except ValueError:
            log.warning("a group of the directory has a DN that is none: %r", dn[:200])
    return found


class Ldap3Directory:
    """A directory server through ldap3. `server` (tests) replaces the network with ldap3's
    MOCK_SYNC strategy: the same binds and searches, no sockets and no TLS."""

    def __init__(self, config: settings.LdapConfig, bind_password: str | None, *, server: Server | None = None) -> None:
        self.config = config
        self.bind_password = bind_password
        self._mock = server

    def server(self) -> Server:
        if self._mock is not None:
            return self._mock
        address = ldap_address(self.config.server_url)
        if address is None:
            raise Unavailable("no LDAP server address is set")
        scheme, host, port = address
        use_ssl = scheme == "ldaps" or self.config.security == "ldaps"
        tls = None
        if use_ssl or self.config.security == "starttls":
            tls = Tls(validate=ssl.CERT_REQUIRED if self.config.verify_certificate else ssl.CERT_NONE, sni=host)
        return Server(host, port=port or (636 if use_ssl else 389), use_ssl=use_ssl, tls=tls, get_info=NONE,
                      connect_timeout=TIMEOUT)

    def _connection(self, user: str | None, password: str | None) -> Connection:
        return Connection(self.server(), user=user or None, password=password or None,
                          client_strategy=MOCK_SYNC if self._mock is not None else SYNC, raise_exceptions=False,
                          read_only=True, receive_timeout=TIMEOUT, auto_referrals=False)

    def _open(self, user: str | None, password: str | None) -> tuple[Connection, bool]:
        """(connection, bound). StartTLS comes before the bind, so a password never travels in
        clear text when StartTLS is set."""
        connection = self._connection(user, password)
        try:
            connection.open()
            if self._mock is None and self.config.security == "starttls" and not connection.start_tls():
                raise Unavailable(f"StartTLS failed ({(connection.result or {}).get('description', 'no answer')})")
            return connection, bool(connection.bind())
        except Unavailable:
            _close(connection)
            raise
        except (LDAPException, ssl.SSLError, OSError) as error:
            _close(connection)
            raise Unavailable(f"cannot talk to the LDAP server: {type(error).__name__}: {str(error)[:200]}") from None

    def _service(self) -> Connection:
        connection, bound = self._open(self.config.bind_dn or None, self.bind_password)
        if not bound:
            description = (connection.result or {}).get("description", "unknown")
            _close(connection)
            raise Unavailable(f"the service account cannot bind ({description})")
        return connection

    def _search(self, connection: Connection, what: str, base: str, query: str, attributes: list[str],
                ok: tuple[int, ...] = USER_SEARCH_OK, **limits: Any) -> list[Any]:
        """The entries; Unavailable when the search failed (no such base, no rights, time limit),
        so that a broken search is never taken for "nothing found"."""
        try:
            connection.search(base, query, SUBTREE, attributes=attributes, time_limit=TIMEOUT, **limits)
        except LDAPException as error:
            raise Unavailable(f"the {what} search failed: {type(error).__name__}: {str(error)[:200]}") from None
        result = connection.result or {}
        if result.get("result", 0) not in ok:
            raise Unavailable(f"the {what} search failed ({result.get('description') or result.get('result')})")
        return list(connection.entries)

    def find_user(self, username: str) -> Entry | None:
        query = self.config.user_filter.replace("{username}", escape_filter_chars(username))
        connection = self._service()
        try:
            found = self._search(connection, "user", self.config.base_dn, query,
                                 [self.config.email_attribute, self.config.name_attribute, "uid"], size_limit=2)
        finally:
            _close(connection)
        if len(found) > 1:
            raise Ambiguous()
        if not found:
            return None
        entry = found[0]
        return Entry(dn=entry.entry_dn, email=_first(entry, self.config.email_attribute),
                     name=_first(entry, self.config.name_attribute), username=_first(entry, "uid") or username)

    def bind_as(self, entry: Entry, password: str) -> bool:
        connection, bound = self._open(entry.dn, password)
        _close(connection)
        return bound

    def groups_of(self, entry: Entry) -> list[str]:
        if not self.config.group_filter:
            return []
        query = (self.config.group_filter.replace("{dn}", escape_filter_chars(entry.dn))
                 .replace("{username}", escape_filter_chars(entry.username)))
        connection = self._service()
        try:
            found = self._search(connection, "group", self.config.group_base_dn or self.config.base_dn, query, [],
                                 ok=GROUP_SEARCH_OK)
        finally:
            _close(connection)
        return _normalized([group.entry_dn for group in found])

    def exists(self, dn: str) -> bool:
        """The entry itself, read by its DN, matching the user filter with any name (an account the filter leaves out,
        such as one disabled in Active Directory, counts as gone; plan 47)."""
        query = self.config.user_filter.replace("{username}", "*")
        connection = self._service()
        try:
            try:
                connection.search(dn, query, BASE, attributes=[], time_limit=TIMEOUT)
            except LDAPException as error:
                raise Unavailable(f"the check of an entry failed: {type(error).__name__}: {str(error)[:200]}") from None
            result = (connection.result or {}).get("result", 0)
            if result == NO_SUCH_OBJECT:
                return False
            if result not in USER_SEARCH_OK:
                raise Unavailable(f"the check of an entry failed ({(connection.result or {}).get('description')})")
            return bool(connection.entries)
        finally:
            _close(connection)


def _close(connection: Connection | None) -> None:
    """Unbind and close the socket (ldap3 leaves the socket of a failed open behind)."""
    if connection is None:
        return
    strategy = getattr(connection, "strategy", None)
    for step in (getattr(connection, "unbind", None), getattr(strategy, "close", None)):
        try:
            if step is not None:
                step()
        except Exception:  # noqa: BLE001 - closing never fails a sign-in
            pass
    sock = getattr(connection, "socket", None)
    if sock is not None:
        try:
            sock.close()
        except OSError:
            pass


@dataclasses.dataclass(frozen=True)
class DemoPerson:
    username: str
    dn: str
    password: str
    email: str
    name: str
    groups: tuple[str, ...]


class DemoDirectory:
    """People from a JSON file instead of a server (S8): {"people": [{"username", "dn", "password",
    "email", "name", "groups": [DN, ...]}]}. The name may be the username or the e-mail, in any
    case, as the default user filter allows; the filters of the settings are not used."""

    def __init__(self, people: list[DemoPerson]) -> None:
        self.people = people

    @classmethod
    def from_file(cls, path: Path) -> DemoDirectory:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls([DemoPerson(username=row["username"], dn=row["dn"], password=row["password"], email=row["email"],
                               name=row["name"], groups=tuple(row.get("groups", ())))
                    for row in data["people"]])

    def _person(self, entry: Entry) -> DemoPerson | None:
        return next((person for person in self.people if person.dn == entry.dn), None)

    def find_user(self, username: str) -> Entry | None:
        wanted = username.strip().lower()
        found = [person for person in self.people if wanted in (person.username.lower(), person.email.lower())]
        if len(found) > 1:
            raise Ambiguous()
        if not found:
            return None
        person = found[0]
        return Entry(dn=person.dn, email=person.email, name=person.name, username=person.username)

    def bind_as(self, entry: Entry, password: str) -> bool:
        person = self._person(entry)
        return person is not None and hmac.compare_digest(person.password.encode(), password.encode())

    def groups_of(self, entry: Entry) -> list[str]:
        person = self._person(entry)
        return _normalized(list(person.groups)) if person is not None else []

    def exists(self, dn: str) -> bool:
        return any(_normalized([person.dn]) == _normalized([dn]) for person in self.people)


def directory_for(db: Session, app_settings: Settings, box: SecretBox) -> Directory:
    """The demo directory while FLOWYARD_LDAP_DEMO_FILE is set (S8), else the configured server."""
    if app_settings.ldap_demo_file is not None:
        return DemoDirectory.from_file(app_settings.ldap_demo_file)
    return Ldap3Directory(settings.load_ldap(db), settings.ldap_bind_password(db, box))


def address_of(typed: str) -> str | None:
    """What may stand in the audit for a typed name: an e-mail address, else nothing (a password typed
    into the name field must never be stored; review of plan 05, I2)."""
    address = accounts.login_address(typed)
    return address if accounts.email_problem(address) is None else None


def _nobody(base_dn: str) -> Entry:
    """The entry an unknown name binds as (NOBODY under the base DN), so it takes the time of a wrong password."""
    return Entry(dn=f"{NOBODY},{base_dn}" if base_dn else NOBODY, email=None, name=None, username="")


def _find(db: Session, directory: Directory, username: str, password: str, base_dn: str, ip: str | None) -> Entry:
    try:
        entry = directory.find_user(username)
        detail = "no entry matches the name"
    except Ambiguous:
        entry, detail = None, "more than one entry matches the name"
    if entry is None:
        try:  # the time of a bind, as for a wrong password (review M5)
            directory.bind_as(_nobody(base_dn), password)
        except Unavailable:
            pass
        raise external.refuse(db, external.NOT_FOUND_IN_DIRECTORY, source="ldap", ip=ip, email=address_of(username),
                              detail=detail)
    return entry


def as_if_asked(directory: Directory, username: str, base_dn: str) -> None:
    """Take the time of asking the directory about a name, without its password: the search, and a bind
    as nobody with a password nobody has. A local sign-in while LDAP is on does it, so the time of a
    wrong password tells no local account from a directory one or an unknown name (review of plan 15,
    I1). Whatever the directory answers is dropped."""
    try:
        directory.find_user(username)
    except (Ambiguous, Unavailable):
        pass
    try:
        directory.bind_as(_nobody(base_dn), secrets.token_urlsafe(24))
    except Unavailable:
        pass


def authenticate(db: Session, username: str, password: str, *, directory: Directory, ip: str | None,
                 admit: Callable[[Entry], bool] | None = None) -> User:
    """The account of a person of the directory whose password the directory took (S1, S3-S6).
    WrongPassword for an empty password (the directory is not asked: an empty password would be an
    anonymous bind, RFC 4513 5.1.2), a name with control characters, or a refused password; Throttled
    when `admit` (the brake of the entry's account) refuses it; Unavailable when the directory did not answer
    (the page says it as a wrong password, S5.3); external.Refused when the person may not sign in.
    The caller starts the session and commits (also after a refusal: its audit event)."""
    username = (username or "").strip()
    if not password or not username or len(username) > MAX_USERNAME or has_control_characters(username):
        raise WrongPassword()
    config = settings.load_ldap(db)
    if not config.enabled:
        raise external.refuse(db, external.NOT_ALLOWED, source="ldap", ip=ip, email=address_of(username),
                              detail="sign-in through LDAP is turned off")
    entry = _find(db, directory, username, password, config.base_dn, ip)
    if admit is not None and not admit(entry):  # the brake of the account, however its name was typed
        raise Throttled()
    if not directory.bind_as(entry, password):
        raise WrongPassword()
    identity = external.Identity(source="ldap", provider_id=None, external_id=entry.dn, email=entry.email,
                                 email_verified=True, name=entry.name, groups=directory.groups_of(entry))
    return external.sign_in(db, identity, external.rules_for_ldap(config), ip=ip)


@dataclasses.dataclass(frozen=True)
class TestReport:
    """What the directory says about a name: found or not (problem: why not, translated), the DN,
    e-mail, name and the normalized DNs of the groups."""

    found: bool
    dn: str | None = None
    email: str | None = None
    name: str | None = None
    groups: tuple[str, ...] = ()
    problem: str | None = None


def test_connection(db: Session, actor: settings.Actor, username: str, *, directory: Directory) -> TestReport:
    """An admin's look at what the directory says about a person (S1): the service account searches,
    nobody binds as the person and nobody signs in. Unavailable comes back as the problem."""
    settings.require_admin(actor)
    try:
        entry = directory.find_user(username.strip())
        if entry is None:
            return TestReport(found=False, problem=NOBODY_FOUND)
        groups = directory.groups_of(entry)
    except Ambiguous:
        return TestReport(found=False, problem=MORE_THAN_ONE)
    except Unavailable as error:
        return TestReport(found=False, problem=str(error))
    return TestReport(found=True, dn=normalize_dn(entry.dn), email=entry.email, name=entry.name, groups=tuple(groups))


__all__ = ["MORE_THAN_ONE", "NOBODY_FOUND", "TIMEOUT", "Ambiguous", "DemoDirectory", "Directory", "Entry", "as_if_asked",
           "Ldap3Directory", "TestReport", "Unavailable", "WrongPassword", "authenticate", "directory_for",
           "test_connection"]
