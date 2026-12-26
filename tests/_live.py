# SPDX-License-Identifier: AGPL-3.0-or-later
"""The application behind a real server on 127.0.0.1, for what the test client cannot do: many requests at once, headers no
client sends, an answer nobody reads."""
from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import httpx
import uvicorn

from flowyard import web_sessions


class Live:
    def __init__(self, app: Any, port: int) -> None:
        self.app, self.port, self.database = app, port, app.state.database

    def cookie(self, user: Any) -> dict[str, str]:
        with self.database.session() as db:
            token = web_sessions.create_session(db, user, max_age=timedelta(hours=1))
        return {"flowyard_session": token}

    def client(self, user: Any = None) -> httpx.Client:
        return httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=60, trust_env=False,
                            cookies=self.cookie(user) if user is not None else None, headers={"X-Flowyard": "1"})

    def raw(self, head: str, body: Any = (), wait: float = 10.0, every: float = 0) -> bytes:
        """What the server answers to these bytes: a head, then the pieces of a body while it takes them, one `every` so
        many seconds."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=wait) as connection:
            connection.sendall(head.replace("\n", "\r\n").encode())
            got = b""
            try:
                for piece in body:
                    connection.sendall(piece)
                    time.sleep(every)
                while chunk := connection.recv(65536):
                    got += chunk
            except OSError:  # it closed on us in the middle: what it said before that counts
                with contextlib.suppress(OSError):
                    got += connection.recv(65536)
            return got


@contextlib.contextmanager
def served(app: Any) -> Iterator[Live]:
    """`app`, whose test client runs its start and its end, behind a server of its own."""
    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", proxy_headers=False, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listening]}, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    try:
        yield Live(app, listening.getsockname()[1])
    finally:
        server.should_exit = True
        thread.join(20)
