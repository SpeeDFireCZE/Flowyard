# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small directory for the tests: an LDAP server on a free port of this computer, with real sockets and real BER, so
what ldap3 sends and how it takes an odd answer is what happens to people. It answers a bind, a search by uid or mail, a
search of groups by member, an entry read by its DN and an entry's number (entryUUID); `odd` answers instead (a function
of the raw request: bytes to send, None for the usual, False to hang up)."""
from __future__ import annotations

import contextlib
import socket
import ssl
import threading
from collections.abc import Callable, Iterator

from flowyard.auth import settings as sign_in
from flowyard.models import User

SERVICE = ("cn=flowyard,dc=x", "service-password")
SUCCESS, NO_SUCH_OBJECT, INVALID_CREDENTIALS, INSUFFICIENT_RIGHTS = 0, 32, 49, 50


def ber(tag: int, value: bytes) -> bytes:
    size = len(value)
    if size < 128:
        return bytes([tag, size]) + value
    length = size.to_bytes((size.bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(length)]) + length + value


def _number(value: int, tag: int = 2) -> bytes:
    return ber(tag, value.to_bytes(max(1, (value.bit_length() + 8) // 8), "big"))


def _text(value: str | bytes) -> bytes:
    return ber(4, value if isinstance(value, bytes) else value.encode())


def _message(number: int, operation: bytes) -> bytes:
    return ber(0x30, _number(number) + operation)


def result(number: int, operation: int, code: int, text: str = "") -> bytes:
    return _message(number, ber(operation, _number(code, 10) + _text("") + _text(text)))


def parts(data: bytes) -> list[tuple[int, bytes]]:
    """(tag, value) of each part of a constructed value."""
    found, at = [], 0
    while at < len(data):
        tag, size, at = data[at], data[at + 1], at + 2
        if size & 0x80:
            count = size & 0x7F
            size, at = int.from_bytes(data[at:at + count], "big"), at + count
        if at + size > len(data):
            raise IndexError
        found.append((tag, data[at:at + size]))
        at += size
    return found


class Directory:
    """`people`: {dn: {attribute: value}} with "userPassword"; `groups`: {dn: the DNs of its members}."""

    def __init__(self, people: dict[str, dict[str, str]] | None = None, groups: dict[str, list[str]] | None = None,
                 odd: Callable[[bytes], bytes | bool | None] | None = None, tls: ssl.SSLContext | None = None) -> None:
        self.people, self.groups, self.odd, self.tls = people or {}, groups or {}, odd, tls
        self.binds: list[tuple[str, str]] = []  # (dn, password) as they came
        self.connections = 0
        self._socket = socket.create_server(("127.0.0.1", 0), backlog=200)
        self.url = f"ldap{'s' if tls else ''}://127.0.0.1:{self._socket.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self) -> None:
        self._socket.close()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _address = self._socket.accept()
                self.connections += 1
                threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection: socket.socket) -> None:
        with contextlib.suppress(OSError):
            connection = self.tls.wrap_socket(connection, server_side=True) if self.tls else connection
        with connection, contextlib.suppress(OSError):
            data = b""
            while chunk := connection.recv(65536):
                data += chunk
                try:
                    requests = parts(data)
                except IndexError:  # more is to come
                    continue
                data = b""
                for _tag, body in requests:
                    said = self.odd(body) if self.odd is not None else None
                    said = self._usual(body) if said is None else said
                    if said is False:
                        return
                    connection.sendall(said)

    def _usual(self, body: bytes) -> bytes | bool:
        (_tag, number), (operation, value), *_controls = parts(body)
        number = int.from_bytes(number, "big")
        if operation == 0x60:
            _version, (_tag, name), (_tag, password) = parts(value)
            name, password = name.decode(), password.decode(errors="replace")
            self.binds.append((name, password))
            right = SERVICE[1] if name == SERVICE[0] else self.people.get(name, {}).get("userPassword")
            return result(number, 0x61, SUCCESS if right is not None and password == right else INVALID_CREDENTIALS)
        if operation == 0x63:
            return self._search(number, value)
        return False  # the farewell

    def _search(self, number: int, value: bytes) -> bytes:
        asked = parts(value)
        base, scope, query, wanted = asked[0][1].decode(), asked[1][1][0], asked[6][1], asked[7][1]
        if scope == 0:  # the entry itself
            found = [base] if base in self.people else []
            code = SUCCESS if found else NO_SUCH_OBJECT
        elif b"member" in query:
            found, code = [dn for dn, members in self.groups.items() if any(one.encode() in query for one in members)], SUCCESS
        else:
            keys, code = ("uid", "mail", "entryUUID"), SUCCESS
            found = [dn for dn, person in self.people.items()
                     if any(_text(person[key].lower()) in query.lower() for key in keys if key in person)]
        names = [name.decode() for _tag, name in parts(wanted)]
        out = b"".join(self._entry(number, dn, {key: value for key, value in self.people.get(dn, {}).items()
                                                if key in names and key != "userPassword"}) for dn in found)
        return out + result(number, 0x65, code)

    @staticmethod
    def _entry(number: int, dn: str, attributes: dict[str, str]) -> bytes:
        rows = b"".join(ber(0x30, _text(name) + ber(0x31, _text(value))) for name, value in attributes.items())
        return _message(number, ber(0x64, _text(dn) + ber(0x30, rows)))


def person(uid: str, **more: str) -> dict[str, str]:
    """An entry's attributes; the password is "<uid>-password"."""
    return {"uid": uid, "cn": uid.title(), "mail": f"{uid}@example.com", "userPassword": f"{uid}-password", **more}


@contextlib.contextmanager
def serving(app, admin_id: int, *given, **settings) -> Iterator[Directory]:
    """A Directory(*given) the instance signs people in through."""
    directory = Directory(*given)
    try:
        turn_on(app, admin_id, directory.url, **settings)
        yield directory
    finally:
        directory.close()


def turn_on(app, admin_id: int, url: str, **settings) -> None:
    changes = {"enabled": True, "server_url": url, "security": "none", "bind_dn": SERVICE[0], "bind_password": SERVICE[1],
               "base_dn": "dc=x", "group_filter": "(member={dn})", **settings}
    with app.state.database.session() as db:
        sign_in.save_ldap(db, db.get(User, admin_id), changes, box=app.state.secret_box, ip=None)
