# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mail over SMTP, the same for the steps (Send email, Notify) and for Flowyard's own letters (flowyard/mail.py): the
addresses somebody typed, a letter, and its way to a server through connections that end (net/held.py)."""
from __future__ import annotations

import base64
import contextlib
import datetime
import re
import smtplib
import socket
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, make_msgid, unquote
from typing import Any

from ..i18n_keys import N_
from .held import Held
from .hosts import ascii_host

DEFAULT_PORTS = {"starttls": 587, "tls": 465, "none": 25}
LONGEST_ADDRESS = 1000  # characters, its name too
MOST_REPLIES = 500  # lines of one answer of the server: smtplib gathers every line of it
GOODBYE_SECONDS = 5
ONE_ADDRESS = N_("Enter one email address, such as flowyard@example.com or \"Flowyard\" <flowyard@example.com>.")
SENDER = re.compile(r"[^\s<>,;@\x00-\x1f\x7f]+(?:@[^\s<>,;@\x00-\x1f\x7f]+)?")


class BadAddress(ValueError):
    """What is no email address, as it was written."""


# --- addresses --------------------------------------------------------------------------------------------------------

def _parts(text: str) -> list[str]:
    """The text cut at its commas and semicolons, but not inside quotes."""
    parts, begin, quoted, escaped = [], 0, False, False
    for place, sign in enumerate(text):
        if escaped:
            escaped = False
        elif sign == "\\" and quoted:
            escaped = True
        elif sign == '"':
            quoted = not quoted
        elif sign in ",;" and not quoted:
            parts.append(text[begin:place])
            begin = place + 1
    return [*parts, text[begin:]]


def addresses(given: Any) -> list[Address]:
    """The addresses of a text (or of a list of them), separated by commas or semicolons: a bare address, <address> or
    "Name" <address>, a domain with accents as xn--…, which every server takes. Nothing between two commas is nobody.
    BadAddress for anything else (a line break, an address without a domain)."""
    if isinstance(given, (list, tuple)):
        return [one for part in given for one in addresses(part)]
    return [_address(part) for part in _parts(str("" if given is None else given)) if part.strip()]


def _address(text: str) -> Address:
    text = text.strip()
    if len(text) > LONGEST_ADDRESS or any(sign in text for sign in "\r\n"):
        raise BadAddress(text)
    found = getaddresses([text])  # strict: ("", "") for what is no address
    name, spec = found[0] if len(found) == 1 else ("", "")
    local, at, domain = spec.rpartition("@")
    if not (local and at and domain) or "@" in local:
        raise BadAddress(text)
    try:
        return Address(display_name=name, addr_spec=f"{local}@{ascii_host(domain) or domain}")
    except (ValueError, IndexError, HeaderParseError):
        raise BadAddress(text) from None


def sender(given: Any) -> Address:
    """Who a letter is from, as a credential holds it: one address with any name before it, or the first of addresses(). Mail
    servers take more here than an address may be: a name of the machine alone (root), numbers (a@[192.168.1.5]), a..b@…"""
    text = str(given or "").strip()
    name, _, spec = text.removesuffix(">").rpartition("<")
    if not name:
        with contextlib.suppress(BadAddress, IndexError):
            return addresses(text)[0]
    if len(text) > LONGEST_ADDRESS or "\n" in text or "\r" in text or not SENDER.fullmatch(spec):
        raise BadAddress(text)
    user, _, domain = spec.partition("@")
    return Address(unquote(name.strip()), user, ascii_host(domain) or domain if domain else "")


# --- a letter ---------------------------------------------------------------------------------------------------------

def letter(sender: Address, to: list[Address], subject: str, text: str, *, at: datetime.datetime,
           cc: list[Address] | None = None, html: str = "") -> EmailMessage:
    """A mail with its headers; `To` only when there is somebody (an empty one is against the rules and looks like spam)."""
    message = EmailMessage()
    message["From"] = sender
    if to:
        message["To"] = to
    if cc:
        message["Cc"] = cc
    message["Subject"] = " ".join(subject.split())  # one line
    message["Date"] = format_datetime(at)
    message["Message-ID"] = make_msgid(domain=sender.domain or "flowyard.invalid")
    if text or not html:
        message.set_content(text)
    if html and text:
        message.add_alternative(html, subtype="html")
    elif html:
        message.set_content(html, subtype="html")
    return message


# --- the way to a server ----------------------------------------------------------------------------------------------

class _Replies:
    """The server's answers with an end to each (`left` lines of it)."""

    def __init__(self, stream: Any) -> None:
        self.stream, self.left = stream, 0

    def readline(self, size: int = -1) -> bytes:
        self.left -= 1
        if self.left < 0:
            raise OSError("the mail server's answers do not end")
        return self.stream.readline(size)

    def close(self) -> None:
        self.stream.close()


def _client(held: Held, security: str, host: str, port: int, pinned: str, timeout: float) -> smtplib.SMTP:
    """An SMTP client connected to the checked address `pinned`, with `host` for TLS's name."""
    base: Any = smtplib.SMTP_SSL if security == "tls" else smtplib.SMTP

    class Pinned(base):
        def _get_socket(self, _host: str, port: int, timeout: float) -> socket.socket:
            sock = held.connect(pinned, port, timeout)
            return self.context.wrap_socket(sock, server_hostname=host) if security == "tls" else sock

        def getreply(self) -> tuple[int, bytes]:
            if self.file is None:
                self.file = _Replies(self.sock.makefile("rb"))
            self.file.left = MOST_REPLIES
            return super().getreply()

        def __exit__(self, *_error: Any) -> None:
            # the mail is on its way (or refused): a goodbye the server answers its own way sent it again with Retry
            with contextlib.suppress(smtplib.SMTPException, OSError, AttributeError):
                self.sock.settimeout(GOODBYE_SECONDS)
                self.docmd("QUIT")
            self.close()

    return Pinned(host, port, timeout=timeout, **({"context": held.tls()} if security == "tls" else {}))


def deliver(held: Held, message: EmailMessage, recipients: list[str], *, security: str, host: str, port: int, pinned: str,
            user: str, password: str, timeout: float) -> list[str]:
    """Send the letter: the recipients the server refused while it took the others. smtplib's errors and OSError when it
    took none, or did not answer within `timeout`."""
    with _client(held, security, host, port, pinned, timeout) as client:
        if security == "starttls":
            client.starttls(context=held.tls())
        if user:
            _sign_in(client, user, password)
        return sorted(client.send_message(message, from_addr=str(message["From"].addresses[0].addr_spec),
                                          to_addrs=recipients))


def _sign_in(client: smtplib.SMTP, user: str, password: str) -> None:
    """The sign-in in UTF-8 when it is not ASCII: smtplib writes ASCII alone, and a password with an accent, which mail
    servers take (RFC 4616), broke every sending with a UnicodeEncodeError (audit of 24. 12. 2026)."""
    if (user + password).isascii():
        client.login(user, password)
        return
    client.ehlo_or_helo_if_needed()
    offered = client.esmtp_features.get("auth", "").upper().split()
    if "LOGIN" in offered and "PLAIN" not in offered:  # Exchange, for one
        code, said = client.docmd("AUTH", f"LOGIN {_in_base64(user)}")
        if code == 334:
            code, said = client.docmd(_in_base64(password))
    else:
        code, said = client.docmd("AUTH", "PLAIN " + _in_base64(f"\0{user}\0{password}"))
    if code != 235:
        raise smtplib.SMTPAuthenticationError(code, said)


def _in_base64(text: str) -> str:
    return base64.b64encode(text.encode()).decode("ascii")
