# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every fake service over HTTP of the tests has in common: a quiet handler that reads a request and answers it,
and a server on a free port of this machine that goes with its `with`."""
from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx


class Handler(BaseHTTPRequestHandler):
    def content(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def lowered(self) -> dict[str, str]:
        """The request's headers by their names in lower case."""
        return {name.lower(): value for name, value in self.headers.items()}

    def answer(self, status: int, body: Any = b"", kind: str = "application/json", **headers: str) -> None:
        """`body`: bytes as they are, anything else as JSON; `headers`: more of them (_ stands for -)."""
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        if raw:
            self.send_header("Content-Type", kind)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args: Any) -> None:
        return


@contextmanager
def serving(handler: type[BaseHTTPRequestHandler], host: str = "127.0.0.1",
            wrap: Callable[[Any], Any] | None = None) -> Iterator[str]:
    """The address (host:port) of the handler's server while the block runs; `wrap` puts TLS on its socket."""
    server = ThreadingHTTPServer((host, 0), handler)
    if wrap:
        server.socket = wrap(server.socket)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"{host}:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def transport(handle: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    """A transport whose answers `handle` makes, each still to be read, as one from the network is."""
    def unread(request: httpx.Request) -> httpx.Response:
        made = handle(request)
        return httpx.Response(made.status_code, headers=made.headers, stream=httpx.ByteStream(made.content))
    return httpx.MockTransport(unread)
