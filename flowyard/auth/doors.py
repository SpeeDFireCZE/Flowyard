# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which door an account signs in through (design 2026-11-28-flowyard-sign-in-one-form; it changes S7
of the design of sign-in): Flowyard finds it from what was typed, nobody chooses it.

- an account that exists goes by its own source (review of plan 15, I2): a local account with a
  password locally, and only locally - its password never goes to the directory, a wrong one is a
  refusal (as Jellyscope does with Jellyfin); an account of a provider that is on to that provider,
  also one made beforehand in Users (its link_provider_id; review C1); any other account (from the
  directory, or of a provider that is off) through LDAP when it is on;
- a name without an account: the providers that are on and allow its domain (allowed_domains), else
  LDAP when it is on;
- else none (the sign-in refuses with the one sentence).

The providers are read before the account, so every name costs the same queries (review M1).

A name with a control character belongs to nobody (PostgreSQL would refuse a NUL even as a parameter)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import accounts
from ..models import OidcProvider, User


@dataclass(frozen=True)
class Door:
    kind: Literal["local", "ldap", "oidc", "none"]
    providers: tuple[int, ...] = ()  # for "oidc": the ids of the providers, by name


def door(db: Session, typed: str, *, ldap_on: bool) -> Door:
    """The door of what was typed (see the module)."""
    address = accounts.login_address(typed)
    if accounts.has_control_characters(address):
        return Door("none")
    providers = db.scalars(select(OidcProvider).where(OidcProvider.enabled.is_(True))
                           .order_by(OidcProvider.name, OidcProvider.id)).all()
    found = db.scalar(select(User).where(User.email == address))
    if found is not None:
        if found.auth_source == "local" and found.password_hash is not None:
            return Door("local")
        if found.auth_source == "oidc":
            own = [provider.id for provider in providers
                   if (found.external_id or "").startswith(provider.issuer + "|")
                   or (found.external_id is None and found.link_provider_id == provider.id)]
            if own:
                return Door("oidc", tuple(own[:1]))
        return Door("ldap") if ldap_on else Door("none")
    domain = address.rpartition("@")[2].lower() if "@" in address else ""
    allowing = tuple(provider.id for provider in providers
                     if domain and domain in {allowed.lower() for allowed in provider.allowed_domains or []})
    if allowing:
        return Door("oidc", allowing)
    return Door("ldap") if ldap_on else Door("none")
