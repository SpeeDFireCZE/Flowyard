# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fake OpenID Connect provider of tests/fake_idp.py as a server on a free port of 127.0.0.1, for
the walk-through (plan 05, Task 7). /authorize signs in `idp.person` at once and sends the browser
back to Flowyard's callback with a code; discovery, JWKS, token and userinfo are FakeIdP's."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlencode

import httpx

from tests.fake_idp import FakeIdP, query

DROPPED = ("content-length", "transfer-encoding", "content-encoding", "connection")


def start(port: int, person: dict[str, Any]) -> tuple[FakeIdP, ThreadingHTTPServer]:
    """The provider at http://127.0.0.1:<port> (its issuer), serving until server.shutdown()."""
    issuer = f"http://127.0.0.1:{port}"
    idp = FakeIdP(issuer)
    idp.person = dict(person)  # type: ignore[attr-defined]

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            url = issuer + self.path
            if self.path.startswith("/authorize"):
                params = query(url)
                code = idp.authorize(url, **idp.person)  # type: ignore[attr-defined]
                self.send_response(302)
                self.send_header("Location", params["redirect_uri"] + "?" + urlencode({"code": code,
                                                                                        "state": params["state"]}))
                self.end_headers()
                return
            length = int(self.headers.get("content-length") or 0)
            request = httpx.Request(method, url, headers=dict(self.headers.items()),
                                    content=self.rfile.read(length) if length else b"")
            answer = idp.handle(request)
            body = answer.content
            self.send_response(answer.status_code)
            for name, value in answer.headers.items():
                if name.lower() not in DROPPED:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
            self._answer("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._answer("POST")

        def log_message(self, *_args: Any) -> None:  # quiet
            return

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return idp, server
