# SPDX-License-Identifier: AGPL-3.0-or-later
"""An SSH connection of a credential of the kind `ssh` (plan 22): to the checked address, the server's key
checked against the credential's SHA256 fingerprint (none given: any key), by a password or a private key."""
from __future__ import annotations

import base64
import hashlib
import io
import socket
from typing import Any

import paramiko

from ...engine import StepFailed
from ...i18n_keys import N_
from . import address, failure, port_of, seconds_left

WRONG_HOST_KEY = N_("The server's key ({key}) is not the one of the credential.")
BAD_KEY = N_("The private key of the credential could not be read.")


def fingerprint(key: paramiko.PKey) -> str:
    """SHA256:… as ssh-keygen -l prints it."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _private_key(text: str) -> paramiko.PKey:
    for kind in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return kind.from_private_key(io.StringIO(text))
        except (paramiko.SSHException, ValueError, IndexError):
            continue
    raise StepFailed(BAD_KEY)


def connect(ctx: Any, values: dict[str, str]) -> paramiko.Transport:
    """An authenticated transport; StepFailed for a refused address, a wrong key or a failed sign-in."""
    port = port_of(values, 22)
    pinned = address(ctx, values["host"], port)
    timeout = seconds_left(ctx)
    try:
        sock = socket.create_connection((pinned, port), timeout=timeout)
        transport = paramiko.Transport(sock)
        transport.banner_timeout = transport.auth_timeout = timeout
        transport.start_client(timeout=timeout)
    except (OSError, paramiko.SSHException, EOFError) as error:
        raise failure(error) from None
    try:
        wanted = (values.get("host_key") or "").strip().rstrip("=")
        offered = transport.get_remote_server_key()
        if wanted and fingerprint(offered) != (wanted if wanted.startswith("SHA256:") else f"SHA256:{wanted}"):
            # the key it offered, its kind and fingerprint (public): which one to compare (review of plan 22)
            raise StepFailed(WRONG_HOST_KEY, key=f"{offered.get_name()} {fingerprint(offered)}")
        if values.get("private_key"):
            transport.auth_publickey(values["user"], _private_key(values["private_key"]))
        else:
            transport.auth_password(values["user"], values.get("password", ""))
    except (paramiko.SSHException, EOFError, OSError) as error:
        transport.close()
        raise failure(error) from None
    except BaseException:  # a wrong key, an unreadable private key: no connection left open
        transport.close()
        raise
    return transport
