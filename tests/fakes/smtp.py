# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small SMTP server for the tests (plan 22): it takes AUTH PLAIN (or LOGIN: OFFERED), STARTTLS or TLS from the start
(with a context of tests/fakes/tls.py), refuses recipients at refused.example.com, and keeps what it was sent."""
from __future__ import annotations

import base64
import socketserver
import threading

RECEIVED: list[dict] = []
OFFERED = "PLAIN"  # the ways of signing in it names


class _Handler(socketserver.StreamRequestHandler):
    tls = None  # an ssl.SSLContext: offers STARTTLS (or speaks TLS from the start, `from_start`)
    from_start = False

    def say(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode())

    def setup(self) -> None:
        if self.tls is not None and self.from_start:
            self.request = self.tls.wrap_socket(self.request, server_side=True)
        super().setup()

    def handle(self) -> None:
        self.say("220 fake ESMTP")
        mail: dict = {"to": [], "auth": None}
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                self.say("250-fake")
                if self.tls is not None and not self.from_start:
                    self.say("250-STARTTLS")
                self.say(f"250 AUTH {OFFERED}")
            elif verb == "STARTTLS":
                self.say("220 go ahead")
                self.wfile.flush()
                self.request = self.tls.wrap_socket(self.request, server_side=True)
                self.rfile, self.wfile = self.request.makefile("rb"), self.request.makefile("wb", buffering=0)
                mail["tls"] = True
            elif verb == "AUTH":
                given = base64.b64decode(line.split(" ")[2])
                if line.split(" ")[1].upper() == "LOGIN":
                    self.say("334 UGFzc3dvcmQ6")
                    mail["auth"] = [given, base64.b64decode(self.rfile.readline().strip())]
                else:
                    mail["auth"] = given.split(b"\0")[1:]
                self.say("235 ok")
            elif verb == "MAIL":
                mail["from"] = line.split(":", 1)[1].strip(" <>")
                self.say("250 ok")
            elif verb == "RCPT":
                recipient = line.split(":", 1)[1].strip(" <>")
                if recipient.endswith("@refused.example.com"):
                    self.say("550 no such user")
                    continue
                mail["to"].append(recipient)
                self.say("250 ok")
            elif verb == "DATA":
                self.say("354 go on")
                body = []
                while (one := self.rfile.readline()) not in (b".\r\n", b""):
                    body.append(one.decode())
                mail["data"] = "".join(body)
                RECEIVED.append(mail)
                mail = {"to": [], "auth": mail["auth"], "tls": mail.get("tls")}
                self.say("250 queued")
            elif verb == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


def start(tls=None, from_start: bool = False) -> tuple[socketserver.ThreadingTCPServer, int]:
    handler = type("Handler", (_Handler,), {"tls": tls, "from_start": from_start})
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]
