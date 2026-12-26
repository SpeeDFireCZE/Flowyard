# SPDX-License-Identifier: AGPL-3.0-or-later
"""The names of a directory's entries (DNs, RFC 4514) in one form, so that two of them can be compared.

One name may be written in many ways: "CN=Smith\\2C John, OU=People", as OpenLDAP writes a comma, is "cn=smith\\, john,
ou=people" of another tool. ldap3's reader leaves them two (a mapping then never matched, and nobody said so), and it
refuses "#" and "=" inside a value, which the RFC allows (audit of 24. 12. 2026)."""
from __future__ import annotations

import re

NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*", re.ASCII)
HEX = re.compile(r"[0-9A-Fa-f]{2}", re.ASCII)
SPECIAL = re.compile(r'[,+"\\<>;=#]')


def _value(text: str, at: int) -> tuple[bytes, str, int]:
    """(the value that begins at `at`, the separator after it or "", where the next part begins)."""
    while text[at:at + 1] == " ":
        at += 1
    found, written = bytearray(), 0  # `written`: up to here a space at the end counts, as it was written with a backslash
    while at < len(text) and text[at] not in ",;+":
        if text[at] != "\\":
            found += text[at].encode()
            at += 1
            continue
        pair = text[at + 1:at + 3]
        if not pair:
            raise ValueError("a backslash at the end")
        found += bytes.fromhex(pair) if HEX.fullmatch(pair) else pair[0].encode()
        at += 3 if HEX.fullmatch(pair) else 2
        written = len(found)
    ends = len(found.rstrip(b" "))
    return bytes(found[:max(ends, written)]), text[at:at + 1], at + 1


def _written(value: bytes) -> str:
    """The value with every special character after a backslash, and what is no text in two hexadecimal digits."""
    try:
        text = value.decode()
    except UnicodeDecodeError:
        return "".join(chr(byte) if byte < 128 else f"\\{byte:02x}" for byte in value.lower())
    text = SPECIAL.sub(lambda match: "\\" + match[0], text.lower()).replace("\0", "\\00")
    ends = len(text.rstrip(" "))
    text = text[:ends] + "\\ " * (len(text) - ends)
    return "\\" + text if text.startswith(" ") else text


def normalize(text: str) -> str:
    """The comparable form of a DN: names and values in lower case, no spaces around them, each character written in one
    way, the parts of one step ("cn=a+uid=b") in order. ValueError for text that is no DN."""
    if not text.strip():
        raise ValueError("no DN")
    steps, step, at, separator = [], [], 0, ","
    while separator:
        name, equals, _rest = text[at:].partition("=")
        if not equals or not NAME.fullmatch(name.strip()):
            raise ValueError(f"not a DN: {text[:200]!r}")
        value, separator, at = _value(text, at + len(name) + 1)
        if not value:
            raise ValueError(f"not a DN: {text[:200]!r}")
        step.append(f"{name.strip().lower()}={_written(value)}")
        if separator != "+":
            steps.append("+".join(sorted(step)))
            step = []
    return ",".join(steps)
