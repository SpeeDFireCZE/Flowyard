# SPDX-License-Identifier: AGPL-3.0-or-later
"""OpenID Connect providers people sign in through (design of sign-in through LDAP and OpenID
Connect, S2 and section 4). flowyard.auth.settings checks and changes them; only an owner of the
instance does."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, UTCDateTime, code_point_string, utcnow

MAX_PROVIDER_NAME = 100
# An account's external_id is "<issuer>|<subject>" in a String(1000), and a subject has up to 255
# characters (OpenID Connect Core, 2).
MAX_ISSUER = 500
MAX_CLIENT_ID = 255
MAX_SCOPES = 500
# The name of the claim with the groups, and a group as the provider names it.
MAX_CLAIM = 200
DEFAULT_SCOPES = "openid email profile"
DEFAULT_GROUPS_CLAIM = "groups"


class OidcProvider(Base):
    __tablename__ = "oidc_providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # What the button on the sign-in page says.
    name: Mapped[str] = mapped_column(code_point_string(MAX_PROVIDER_NAME))
    # Exactly as the provider's ID tokens give it in "iss"; one provider per issuer, so an account's
    # "<issuer>|<subject>" names one provider.
    issuer: Mapped[str] = mapped_column(String(MAX_ISSUER), unique=True)
    client_id: Mapped[str] = mapped_column(String(MAX_CLIENT_ID))
    # Encrypted with the instance's key (SecretBox); None after the key was forgotten.
    client_secret: Mapped[str | None] = mapped_column(Text, default=None)
    scopes: Mapped[str] = mapped_column(String(MAX_SCOPES), default=DEFAULT_SCOPES)
    groups_claim: Mapped[str] = mapped_column(String(MAX_CLAIM), default=DEFAULT_GROUPS_CLAIM)
    # Lower-case domains; an empty list allows every domain.
    allowed_domains: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Values of the groups claim; an empty list requires none.
    required_groups: Mapped[list[str]] = mapped_column(JSON, default=list)
    # [{"claim": value, "group_id": id} | {"claim": value, "role": "admin"}]
    mappings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    # For providers that do not send email_verified (S12).
    trust_email_without_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where the server's calls go instead of the public issuer, http allowed (the owner, 3. 12.: a provider behind a
    # proxy in the same cluster): scheme://host[:port]; None: the issuer itself.
    internal_url: Mapped[str | None] = mapped_column(String(MAX_ISSUER), default=None)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    def __repr__(self) -> str:  # never the client secret, not even encrypted
        return f"OidcProvider(id={self.id!r}, name={self.name!r}, issuer={self.issuer!r}, enabled={self.enabled!r})"
