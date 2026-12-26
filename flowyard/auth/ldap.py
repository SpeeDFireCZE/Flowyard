# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in through an LDAP directory (design of sign-in through LDAP and OpenID Connect, S1, S5,
S8; plan 05, Task 3). Adapted from Flowyard's prototype (same author).

- A Directory finds a person by what they typed (the user filter, filled with the escaped name;
  exactly one entry, else nobody), binds as that entry with their password, and lists the
  normalized DNs of their groups (the group filter with {dn} and {username}, where {username} is
  the entry's uid when it has one: the typed text may be an e-mail, which finds no memberUid group,
  and the sync would then take every membership away). Without a group filter it says nothing about
  groups, which is not "in none" (S5.2).
- Ldap3Directory talks to a server through ldap3: LDAPS or StartTLS before any bind, certificates
  checked unless turned off, 5 s to connect and for each piece of an answer. Whatever keeps it from
  answering - no connection, TLS, no LDAP on the other side, a service account that cannot bind, a
  failed search - is Unavailable, which the sign-in page says as a wrong password (S5.3); the detail
  goes to the log only. A failed group search is never "no groups" (S5.2). A server that kept us
  waiting is not asked again for SILENT_FOR seconds.
- An entry has a number of its own in the directory (Entry.number), which stays when it is moved or
  renamed, while its DN goes to whoever gets the place next: external.py finds the account by it, and by when the
  entry was made (Entry.made) where it does not know the number yet.
- DemoDirectory (FLOWYARD_LDAP_DEMO_FILE, S8) reads people and their groups from a JSON file, for
  trying LDAP out without a server; the app warns at start while it is set.
- authenticate() turns a successful bind into the account through flowyard.auth.external
  (S3-S6); test_connection() lets an admin see what the directory says about a person, without
  their password and without signing anybody in.
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import hmac
import json
import logging
import re
import secrets
import ssl
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ldap3 import BASE, MOCK_SYNC, NONE, SUBTREE, SYNC, Connection, Server, Tls
from ldap3.utils.conv import escape_filter_chars
from sqlalchemy.orm import Session

from .. import accounts
from ..i18n_keys import N_
from ..models import User
from ..text_keys import has_control_characters
from . import dn as dns
from . import external, settings
from .checks import PLACEHOLDER, ldap_address

if TYPE_CHECKING:
    from ..config import Settings
    from ..secret_box import SecretBox

TIMEOUT = 5  # seconds to connect and to wait for the next piece of an answer (Review Focus 4)
SILENT_FOR = 10.0  # seconds a server that kept us waiting is not asked again
# the number of an entry (RFC 4530) and when it was made (RFC 4512), and Active Directory's names of both
OWN = ("entryUUID", "objectGUID", "createTimestamp", "whenCreated")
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


class Ambiguous(Exception):
    """More than one entry matches the name."""


@dataclasses.dataclass(frozen=True)
class Entry:
    """A person of the directory: the DN as the directory gave it, the e-mail and name attributes,
    the name {username} stands for in the group filter (the uid, else what was typed), the
    directory's own number of the entry and when it was made, when it tells them."""

    dn: str
    email: str | None
    name: str | None
    username: str
    number: str | None = None
    made: datetime | None = None


class WrongPassword(Exception):
    """The password cannot be one, or the directory refused it; `entry`: whose it is not."""

    def __init__(self, entry: Entry | None = None) -> None:
        super().__init__()
        self.entry = entry


class Throttled(WrongPassword):
    """The brake refused the account the name found (admit() said no)."""


# (the DN, the number) an account is known by
Known = tuple[str, str | None]


class Directory(Protocol):
    def find_user(self, username: str) -> Entry | None:
        """The one entry of the name; None when none matches, Ambiguous when more do."""

    def bind_as(self, entry: Entry, password: str) -> bool:
        """Whether the password is the entry's."""

    def groups_of(self, entry: Entry) -> list[str] | None:
        """The normalized DNs of the entry's groups; None when it is not asked about groups."""

    def look_up(self, people: Sequence[Known]) -> list[Entry | None]:
        """The entry of each number, else what is at the DN now (is_theirs() says whose that is), None where the directory
        has neither as one who may sign in (plan 47); Unavailable when it cannot be asked."""

    def with_address(self, addresses: Sequence[str]) -> set[str]:
        """Those of the e-mail addresses that an entry who may sign in has."""


def _first(entry: Any, attribute: str) -> str | None:
    """The first value of an attribute, its name in any case."""
    values = next((found for name, found in entry.entry_attributes_as_dict.items() if name.lower() == attribute.lower()), None)
    if not values:
        return None
    value = values[0] if isinstance(values, (list, tuple)) else values
    return str(value).strip() or None


def _raw(entry: Any, *names: str) -> bytes:
    """The first value of the first of the attributes the entry has, as the directory sent it."""
    there = {name.lower(): values[0] for name, values in entry.entry_raw_attributes.items() if values}
    found = next((there[name.lower()] for name in names if name.lower() in there), b"")
    return found if isinstance(found, bytes) else str(found).encode()


def _number(entry: Any) -> str | None:
    """The directory's own number of an entry: entryUUID as text, objectGUID (16 bytes) in hexadecimal digits."""
    return (_raw(entry, "entryUUID").decode("ascii", "replace").lower() or _raw(entry, "objectGUID").hex())[:64] or None


def _made(entry: Any) -> datetime | None:
    """When the directory made the entry."""
    said = re.fullmatch(rb"(\d{14})([.,]\d+)?Z", _raw(entry, "createTimestamp", "whenCreated"))
    try:
        return datetime.strptime(said[1].decode(), "%Y%m%d%H%M%S").replace(tzinfo=UTC) if said else None
    except ValueError:
        return None


def _of_number(number: str) -> str:
    """The filter that finds the entry of a number."""
    if "-" in number:
        return f"(entryUUID={escape_filter_chars(number)})"
    return "(objectGUID=" + "".join(f"\\{byte:02x}" for byte in bytes.fromhex(number)) + ")"


def _normalized(names: list[str]) -> list[str]:
    found = []
    for name in names:
        try:
            found.append(dns.normalize(name))
        except ValueError:
            log.warning("a group of the directory has a DN that is none: %r", name[:200])
    return found


_silent: dict[Any, tuple[float, str]] = {}  # by a server's address: until when it is not asked, and why
now = time.monotonic  # the clock of that memory (tests move it)


def _answered(question: Callable[..., Any]) -> Callable[..., Any]:
    """A question to the server: whatever keeps it from an answer is Unavailable. ldap3 raises errors of its own only
    while the other side speaks LDAP: a web server on that port is a KeyError, a name that cannot be one a UnicodeError
    (audit of 24. 12. 2026: with a typo in the address every sign-in was a 500, a local admin's too)."""
    @functools.wraps(question)
    def asked(self: Ldap3Directory, *given: Any) -> Any:
        place, began = (self.config.server_url, self.config.security), now()
        until, said = _silent.get(place, (began, ""))
        if until > began:
            raise Unavailable(said)
        try:
            return question(self, *given)
        except Ambiguous:
            raise
        except Unavailable as error:
            said = str(error)
        except Exception as error:  # noqa: BLE001 - as said above
            said = f"cannot talk to the LDAP server: {type(error).__name__}: {str(error)[:200]}"
        if now() - began > TIMEOUT - 0.5:
            _silent[place] = (now() + SILENT_FOR, said)
        raise Unavailable(said)
    return asked


class _Tls(Tls):
    """TLS as Python checks it: ldap3's own check of a certificate's name knows none for an IP address."""

    def wrap_socket(self, connection: Connection, do_handshake: bool = False) -> None:
        context = ssl.create_default_context()
        if self.validate == ssl.CERT_NONE:
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        connection.socket = context.wrap_socket(connection.socket, server_hostname=self.sni,
                                                do_handshake_on_connect=do_handshake)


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
            tls = _Tls(validate=ssl.CERT_REQUIRED if self.config.verify_certificate else ssl.CERT_NONE, sni=host)
        return Server(host, port=port or (636 if use_ssl else 389), use_ssl=use_ssl, tls=tls, get_info=NONE,
                      connect_timeout=TIMEOUT)

    def _open(self, user: str | None, password: str | None) -> tuple[Connection, bool]:
        """(connection, bound). StartTLS comes before the bind, so a password never travels in clear text when StartTLS
        is set. The password goes as its bytes: ldap3 writes a text anew (NFKC), so "m²-Haus" was "m2-Haus" to the
        directory and always wrong, and a megabyte of it took eight seconds (audit of 24. 12. 2026)."""
        connection = Connection(self.server(), user=user or None, password=password.encode() if password else None,
                                client_strategy=MOCK_SYNC if self._mock is not None else SYNC, raise_exceptions=False,
                                read_only=True, receive_timeout=TIMEOUT, auto_referrals=False)
        try:
            connection.open()
            if self._mock is None and self.config.security == "starttls" and not connection.start_tls():
                raise Unavailable(f"StartTLS failed ({(connection.result or {}).get('description', 'no answer')})")
            return connection, bool(connection.bind())
        except BaseException:
            _close(connection)
            raise

    @contextlib.contextmanager
    def _service(self) -> Iterator[Connection]:
        """A connection of the service account."""
        connection, bound = self._open(self.config.bind_dn or None, self.bind_password)
        try:
            if not bound:
                raise Unavailable("the service account cannot bind "
                                  f"({(connection.result or {}).get('description', 'unknown')})")
            yield connection
        finally:
            _close(connection)

    @staticmethod
    def _search(connection: Connection, what: str, base: str, query: str, attributes: Sequence[str] = (),
                scope: str = SUBTREE, ok: tuple[int, ...] = USER_SEARCH_OK, **limits: Any) -> list[Any]:
        """The entries; Unavailable when the search failed (no such base, no rights, time limit),
        so that a broken search is never taken for "nothing found"."""
        connection.search(base, query, scope, attributes=list(attributes), time_limit=TIMEOUT, **limits)
        result = connection.result or {}
        if result.get("result", 0) not in ok:
            raise Unavailable(f"the {what} search failed ({result.get('description') or result.get('result')})")
        return list(connection.entries) if result.get("result", 0) != NO_SUCH_OBJECT else []

    def _people(self, connection: Connection, base: str, query: str, *limits: Any, **more: Any) -> list[Entry]:
        email, name = self.config.email_attribute, self.config.name_attribute
        return [Entry(dn=one.entry_dn, email=_first(one, email), name=_first(one, name), username=_first(one, "uid") or "",
                      number=_number(one), made=_made(one))
                for one in self._search(connection, "user", base, query, (email, name, "uid", *OWN), *limits, **more)]

    @_answered
    def find_user(self, username: str) -> Entry | None:
        query = self.config.user_filter.replace("{username}", escape_filter_chars(username))
        with self._service() as connection:
            found = self._people(connection, self.config.base_dn, query, size_limit=2)
        if len(found) > 1:
            raise Ambiguous()
        return dataclasses.replace(found[0], username=found[0].username or username) if found else None

    @_answered
    def bind_as(self, entry: Entry, password: str) -> bool:
        if not entry.dn or not password:  # either would bind as nobody, which the directory takes from anybody
            return False
        connection, bound = self._open(entry.dn, password)
        _close(connection)
        return bound

    @_answered
    def groups_of(self, entry: Entry) -> list[str] | None:
        if not self.config.group_filter:
            return None
        # both at once: a name with "{username}" in it is no place to fill in
        values = {"dn": escape_filter_chars(entry.dn), "username": escape_filter_chars(entry.username)}
        query = PLACEHOLDER.sub(lambda match: values[match[1]], self.config.group_filter)
        with self._service() as connection:
            found = self._search(connection, "group", self.config.group_base_dn or self.config.base_dn, query,
                                 ok=GROUP_SEARCH_OK)
        return _normalized([group.entry_dn for group in found])

    @_answered
    def look_up(self, people: Sequence[Known]) -> list[Entry | None]:
        """By the entry's number, else by its DN, each matching the user filter with any name (an account the filter
        leaves out, such as one disabled in Active Directory, counts as gone; plan 47)."""
        anybody, found = self.config.user_filter.replace("{username}", "*"), []
        with self._service() as connection:
            for dn, number in people:
                there = self._people(connection, self.config.base_dn, f"(&{_of_number(number)}{anybody})") if number else []
                if not there and not dn.startswith(external.NAMELESS):
                    there = self._people(connection, dn, anybody, BASE, (*USER_SEARCH_OK, NO_SUCH_OBJECT))
                found.append(there[0] if there else None)
        return found

    @_answered
    def with_address(self, addresses: Sequence[str]) -> set[str]:
        """By the e-mail attribute: the user filter may take another name alone."""
        anybody = self.config.user_filter.replace("{username}", "*")
        with self._service() as connection:
            return {one for one in addresses if self._people(
                connection, self.config.base_dn, f"(&({self.config.email_attribute}={escape_filter_chars(one)}){anybody})")}


def _close(connection: Connection) -> None:
    """Unbind and close the socket (ldap3 leaves the socket of a failed open behind); closing never fails a sign-in."""
    for step in (connection.unbind, connection.strategy.close, lambda: connection.socket.close()):
        with contextlib.suppress(Exception):
            step()


@dataclasses.dataclass(frozen=True)
class DemoPerson:
    username: str
    dn: str
    password: str
    email: str
    name: str
    groups: tuple[str, ...]
    number: str | None = None


class DemoDirectory:
    """People from a JSON file instead of a server (S8): {"people": [{"username", "dn", "password",
    "email", "name", "groups": [DN, ...], "number"}]}. The name may be the username or the e-mail, in any
    case, as the default user filter allows; the filters of the settings are not used."""

    def __init__(self, people: list[DemoPerson]) -> None:
        self.people = people

    @classmethod
    def from_file(cls, path: Path) -> DemoDirectory:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls([DemoPerson(username=row["username"], dn=row["dn"], password=row["password"], email=row["email"],
                               name=row["name"], groups=tuple(row.get("groups", ())), number=row.get("number"))
                    for row in data["people"]])

    def _person(self, entry: Entry) -> DemoPerson | None:
        return next((person for person in self.people if person.dn == entry.dn), None)

    @staticmethod
    def _entry(person: DemoPerson) -> Entry:
        return Entry(dn=person.dn, email=person.email, name=person.name, username=person.username, number=person.number)

    def find_user(self, username: str) -> Entry | None:
        wanted = username.strip().lower()
        found = [person for person in self.people if wanted in (person.username.lower(), person.email.lower())]
        if len(found) > 1:
            raise Ambiguous()
        return self._entry(found[0]) if found else None

    def bind_as(self, entry: Entry, password: str) -> bool:
        person = self._person(entry)
        return person is not None and hmac.compare_digest(person.password.encode(), password.encode())

    def groups_of(self, entry: Entry) -> list[str]:
        person = self._person(entry)
        return _normalized(list(person.groups)) if person is not None else []

    def look_up(self, people: Sequence[Known]) -> list[Entry | None]:
        by_number = {person.number: self._entry(person) for person in self.people if person.number}
        by_name = {dns.normalize(person.dn): self._entry(person) for person in self.people}
        return [by_number.get(number) or by_name.get(dn) for dn, number in people]

    def with_address(self, addresses: Sequence[str]) -> set[str]:
        return {one for one in addresses if any(person.email.lower() == one.lower() for person in self.people)}


def directory_for(db: Session, app_settings: Settings, box: SecretBox) -> Directory:
    """The demo directory while FLOWYARD_LDAP_DEMO_FILE is set (S8), else the configured server."""
    if app_settings.ldap_demo_file is not None:
        return DemoDirectory.from_file(app_settings.ldap_demo_file)
    return Ldap3Directory(settings.load_ldap(db), settings.ldap_bind_password(db, box))


def _nobody(base_dn: str) -> Entry:
    """The entry an unknown name binds as (NOBODY under the base DN), so it takes the time of a wrong password."""
    return Entry(dn=f"{NOBODY},{base_dn}" if base_dn else NOBODY, email=None, name=None, username="")


def _can_be_right(username: str, password: str) -> bool:
    """Whether the directory is asked at all: never with an empty password (an anonymous bind, RFC 4513 5.1.2), nor with
    what can be nobody's name or password. No door's time may tell which it was: as_if_asked() goes by it too."""
    return (0 < len(password) <= accounts.MAX_PASSWORD_LENGTH and "\0" not in password
            and 0 < len(username) <= MAX_USERNAME and not has_control_characters(username))


def as_if_asked(directory: Directory, username: str, password: str, base_dn: str) -> None:
    """Take the time of asking the directory about a name, without its password: the search, and a bind
    as nobody with a password nobody has. A local sign-in while LDAP is on does it, so the time of a
    wrong password tells no local account from a directory one or an unknown name (review of plan 15,
    I1). Whatever the directory answers is dropped; one that does not answer is not asked twice, as for
    a name it has."""
    if not _can_be_right(username, password):
        return
    with contextlib.suppress(Unavailable):
        with contextlib.suppress(Ambiguous):
            directory.find_user(username)
        directory.bind_as(_nobody(base_dn), secrets.token_urlsafe(24))


def _identity(directory: Directory, username: str, password: str, base_dn: str,
              admit: Callable[[Entry], bool] | None) -> external.Identity | str:
    """The person of the directory whose password it took, or why nobody has the name; WrongPassword, Throttled and
    Unavailable as authenticate() says."""
    try:
        entry = directory.find_user(username)
        problem = "no entry matches the name"
    except Ambiguous:
        entry, problem = None, "more than one entry matches the name"
    if entry is None:
        with contextlib.suppress(Unavailable):  # the time of a bind, as for a wrong password (review M5)
            directory.bind_as(_nobody(base_dn), password)
        return problem
    if admit is not None and not admit(entry):  # the brake of the account, however its name was typed
        raise Throttled(entry)
    if not directory.bind_as(entry, password):
        raise WrongPassword(entry)
    return external.of_entry(entry, directory.groups_of(entry))


def authenticate(db: Session, username: str, password: str, *, directory: Directory, ip: str | None,
                 admit: Callable[[Entry], bool] | None = None) -> User:
    """The account of a person of the directory whose password the directory took (S1, S3-S6).
    WrongPassword for a name or password that cannot be right (the directory is not asked) or that it
    refused; Throttled when `admit` (the brake of the entry's account) refuses it; Unavailable when the
    directory did not answer (the page says it as a wrong password, S5.3); external.Refused when the
    person may not sign in. The session is committed before the directory is asked: a dozen people waiting
    for a silent one held every connection of the pool. The caller starts the session and commits (also
    after a refusal: its audit event)."""
    username = (username or "").strip()
    if not _can_be_right(username, password):
        raise WrongPassword()
    config, address = settings.load_ldap(db), accounts.address_of(username)
    if not config.enabled:
        raise external.refuse(db, external.NOT_ALLOWED, source="ldap", ip=ip, email=address,
                              detail="sign-in through LDAP is turned off")
    db.commit()
    found = _identity(directory, username, password, config.base_dn, admit)
    if isinstance(found, str):
        raise external.refuse(db, external.NOT_FOUND_IN_DIRECTORY, source="ldap", ip=ip, email=address, detail=found)
    return external.sign_in(db, found, ip=ip)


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
    _silent.clear()
    db.commit()  # the connection goes back to the pool while the directory is asked
    try:
        entry = directory.find_user(username.strip())
        if entry is None:
            return TestReport(found=False, problem=NOBODY_FOUND)
        groups = directory.groups_of(entry) or ()
    except Ambiguous:
        return TestReport(found=False, problem=MORE_THAN_ONE)
    except Unavailable as error:
        return TestReport(found=False, problem=str(error))
    return TestReport(found=True, dn=entry.dn, email=entry.email, name=entry.name, groups=tuple(groups))

