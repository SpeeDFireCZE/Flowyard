# SPDX-License-Identifier: AGPL-3.0-or-later
"""An SSH connection of a credential of the kind `ssh` (plan 22): to the checked address, the server's key
checked against the credential's SHA256 fingerprint (none given: any key), by a password or a private key."""
from __future__ import annotations

import base64
import hashlib
import io
from typing import Any

import paramiko
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization

from ...engine import StepFailed
from ...i18n_keys import N_
from ...net.held import Held
from . import address, port_of, seconds_left

WRONG_HOST_KEY = N_("The server's key ({key}) is not the one of the credential.")
BAD_KEY = N_("The private key of the credential could not be read.")
LOCKED_KEY = N_("The private key of the credential has a passphrase: give one without it.")


def fingerprint(key: paramiko.PKey) -> str:
    """SHA256:… as ssh-keygen -l prints it."""
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def _private_key(text: str) -> paramiko.PKey:
    """The key in any of its usual forms: OpenSSH's, RSA's and EC's own, and PKCS#8 (named by no kind), which openssl and
    clouds write and paramiko does not read."""
    text = text.strip() + "\n"
    try:
        read = serialization.load_ssh_private_key if "BEGIN OPENSSH" in text else serialization.load_pem_private_key
        text = read(text.encode(), password=None).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()).decode()
    except TypeError:  # the library's way to say that it is encrypted
        raise StepFailed(LOCKED_KEY) from None
    except (ValueError, UnsupportedAlgorithm):
        raise StepFailed(BAD_KEY) from None
    for kind in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
        try:
            return kind.from_private_key(io.StringIO(text))
        except (paramiko.SSHException, ValueError, IndexError):
            continue
    raise StepFailed(BAD_KEY)


def connect(ctx: Any, values: dict[str, str], held: Held) -> paramiko.Transport:
    """An authenticated transport over a connection of `held`, which closes it; StepFailed for a refused address, a wrong
    key of the server or an unreadable one of the credential."""
    port = port_of(values, 22)
    pinned = address(ctx, values["host"], port)
    timeout = seconds_left(ctx)
    transport = paramiko.Transport(held.connect(pinned, port, timeout))
    try:
        transport.banner_timeout = transport.auth_timeout = timeout
        transport.start_client(timeout=timeout)
        wanted = (values.get("host_key") or "").strip().rstrip("=")
        offered = transport.get_remote_server_key()
        if wanted and fingerprint(offered) != (wanted if wanted.startswith("SHA256:") else f"SHA256:{wanted}"):
            # the key it offered, its kind and fingerprint (public): which one to compare (review of plan 22)
            raise StepFailed(WRONG_HOST_KEY, key=f"{offered.get_name()} {fingerprint(offered)}")
        if values.get("private_key"):
            transport.auth_publickey(values["user"], _private_key(values["private_key"]))
        else:
            transport.auth_password(values["user"], values.get("password", ""))
    except BaseException:
        transport.close()  # its thread too: the caller never gets it
        raise
    return transport
