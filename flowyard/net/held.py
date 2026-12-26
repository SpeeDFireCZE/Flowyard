# SPDX-License-Identifier: AGPL-3.0-or-later
"""The connections of a library that knows nothing of the run it works for (FTP, SSH, SMB, SMTP, the databases): it has a
time for each answer, or none, and never one for all of them, so a server that fell silent or sent a byte now and then kept
the run's worker for hours, past the run's time and Cancel (audit of 24. 12. 2026).

Held looks three times a second whether the work may go on; when it may not, the connections given to it are shut down and
the library fails at once, whatever it waits for: a connection that nobody takes, TLS nobody answers, a server that reads no
more. When the block ends all of them are closed, also what a sign-in that failed left open."""
from __future__ import annotations

import contextlib
import socket
import ssl
import struct
import threading
import time
from collections.abc import Callable, Iterator

LOOK_SECONDS = 0.3
COUNT_SECONDS = 0.05  # how often what came is counted, when it has a most
LONGER_SECONDS = 5.0  # to take back what was begun
FIRST_SECONDS = 1.0  # after the connections that are cut first, for whoever takes back to say so (longer)
# a server that is gone is found out within a minute, also where the library waits for as long as the run lasts
KEEP_ALIVE = ((socket.SOL_SOCKET, "SO_KEEPALIVE", 1), (socket.IPPROTO_TCP, "TCP_KEEPIDLE", 30),
              (socket.IPPROTO_TCP, "TCP_KEEPINTVL", 10), (socket.IPPROTO_TCP, "TCP_KEEPCNT", 3))


def _received(sock: socket.socket) -> int:
    """The bytes that came over a connection, as Linux counts them (tcp_info.tcpi_bytes_received); 0 where nobody does."""
    try:
        info = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 136)
    except (OSError, AttributeError):
        return 0
    return struct.unpack_from("=Q", info, 128)[0] if len(info) >= 136 else 0


class Held:
    """`with Held(deadline, cancelled) as held:` until `deadline` (time.monotonic()), and as long as `cancelled` is not so.
    `most`: the bytes a server may send, for a library that takes an answer into the memory whole."""

    def __init__(self, deadline: float, cancelled: Callable[[], bool] = lambda: False, most: int | None = None) -> None:
        self.deadline, self.last, self.cancelled, self.most = deadline, deadline, cancelled, most
        self.cut = False  # the connections were shut down: whatever the library says, this is why it failed
        self.flooded = False  # it was for `most`
        self._sockets: list[socket.socket] = []
        self._first: list[socket.socket] = []  # those that are cut before the others
        self._left: list[socket.socket] = []  # those a thread of their library closes, once they are shut down
        self._until: float | None = None
        self._takes_back = False  # whoever works sees the end by themselves, and needs the connection once more
        self._ended = threading.Event()

    def __enter__(self) -> Held:
        threading.Thread(target=self._watch, name="flowyard-held", daemon=True).start()
        return self

    def __exit__(self, *_error: object) -> None:
        self._ended.set()
        self._shut_down(self._sockets)
        for one in self._sockets:
            if not any(one is left for left in self._left):
                with contextlib.suppress(OSError):
                    one.close()

    def _watch(self) -> None:
        while not self._ended.wait(LOOK_SECONDS if self.most is None else COUNT_SECONDS):
            self.flooded = self.flooded or self.most is not None and any(_received(one) > self.most for one in list(self._sockets))
            over = time.monotonic() > (self.deadline if self._until is None else self._until)
            if self.flooded or over or (self._until is None and self.cancelled()):
                self.cut = True
                if self._first:
                    self._until = time.monotonic() + FIRST_SECONDS
                    for one in self._first:
                        self.drop(one)
                    self._first = []
                    continue
                if self._takes_back and self._until is None and not self.flooded:
                    self._until = time.monotonic() + LONGER_SECONDS
                    continue
                self._shut_down(self._sockets)  # and at the next look again: one that is only being made may not be cut yet

    @staticmethod
    def _shut_down(sockets: list[socket.socket]) -> None:
        for one in list(sockets):
            with contextlib.suppress(OSError):
                # never a TLS connection's own shutdown: it ends TLS first, and what the library writes in that moment goes
                # out in clear (review of the audit's changes)
                socket.socket.shutdown(one, socket.SHUT_RDWR)

    def drop(self, sock: socket.socket) -> None:
        """Ended at once, what is on its way over a slow line thrown away as it closes: a server that still gets the half
        of a file answers nothing else until it has it."""
        with contextlib.suppress(OSError):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self._shut_down([sock])

    def within(self, seconds: float) -> None:
        """What comes next has `seconds`, never past the end given at first."""
        self.deadline = min(self.last, time.monotonic() + seconds)

    def add(self, sock: socket.socket, *, close: bool = True, first: bool = False) -> socket.socket:
        """A connection the library has made: the object it uses itself, never a copy (one keeps an FTP upload's connection
        open, and the server waits for its end). `close` off: a thread of the library reads it and closes it itself. `first`:
        cut before the others, which may still take back what went over it."""
        if first:
            self._first.append(sock)
        if not close:
            self._left.append(sock)
        if not any(one is sock for one in self._sockets):
            self._sockets.append(sock)
            for level, option, value in KEEP_ALIVE:
                with contextlib.suppress(OSError, AttributeError):  # not every system has them all
                    sock.setsockopt(level, getattr(socket, option), value)
        if self.cut:  # it came as the others were shut down
            self._shut_down([sock])
        return sock

    def connect(self, address: str, port: int, timeout: float | None, *, copied: bool = False) -> socket.socket:
        """A connection to a checked address, or to the first address of a name that takes one, held while it is made too.
        `copied`: a copy is held, for a library that takes the connection into TLS by itself; the server sees its end when
        the block ends."""
        failed: OSError = ConnectionAbortedError("the work it is for has ended")
        for family, kind, _proto, _name, place in socket.getaddrinfo(address, port, type=socket.SOCK_STREAM):
            if self.cut:
                break
            made = socket.socket(family, kind)
            self.add(made.dup() if copied else made)
            try:
                made.settimeout(timeout)
                made.connect(place)
            except OSError as error:
                made.close()
                failed = error
            else:
                return made
        raise failed

    def tls(self, context: ssl.SSLContext | None = None) -> ssl.SSLContext:
        """A context whose connections are held from their first word, for a library that takes one into TLS by itself."""
        held = self

        class Socket(ssl.SSLSocket):
            def do_handshake(self, block: bool = False) -> None:
                held.add(self)
                super().do_handshake(block)

        context = context or ssl.create_default_context()
        context.sslsocket_class = Socket
        return context

    @contextlib.contextmanager
    def taking_back(self) -> Iterator[None]:
        """While the block works, the end cuts the connections LONGER_SECONDS later: its step sees the end at its next piece
        and takes back over them what it began (SFTP and SMB have one connection for everything)."""
        self._takes_back = True
        try:
            yield
        finally:
            self._takes_back = False

    @contextlib.contextmanager
    def longer(self) -> Iterator[None]:
        """A few seconds past the end, to take back what was begun."""
        self._until = time.monotonic() + LONGER_SECONDS
        try:
            yield
        finally:
            self._until = None
