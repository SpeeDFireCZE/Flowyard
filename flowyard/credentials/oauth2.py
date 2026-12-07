# SPDX-License-Identifier: AGPL-3.0-or-later
"""A generic OAuth2 credential (plan 45; the owner chose it on 4. 12.; spec 2026-12-05 OAuth2).

- Its values: the grant (authorization_code or client_credentials), the authorization and token addresses, the
  client's id and secret, the scopes. Its hosts: where the access token may go (as a bearer token's).
- **Authorization code:** Connect (one who manages the credential, per environment) goes to the provider's page with
  a state Flowyard encrypted (who, which credential and environment, until when, the PKCE verifier) and comes back to
  /credentials/oauth2/callback; the code is changed for tokens at the token address (the client's id and secret in
  the body, the verifier). The tokens are kept encrypted in oauth_tokens; a run takes the access token and, a minute
  before it runs out, a new one with the refresh token.
- **Client credentials:** no Connect; a run gets a token at the token address when it has none or it ran out.
- The token address goes through the network guard as a step's address: an internal one only when an admin
  allowed its host for HTTP Request (Settings → Runs; review of the night, I1)."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, OAuthToken, User, utcnow
from ..secret_box import SecretBox, SecretBoxError
from . import access

CALLBACK = "/credentials/oauth2/callback"
STATE_MINUTES = 15
EARLY = timedelta(seconds=60)  # a token this close to its end is renewed first
TIMEOUT = 20.0

NOT_CONNECTED = N_("The credential “{name}” is not connected yet: open it and choose Connect.")
TOKEN_REFUSED = N_("The provider of “{name}” gave no token: {detail}")
NO_PUBLIC_URL = N_("Connecting needs Flowyard's public address (FLOWYARD_PUBLIC_URL): the provider sends you back "
                   "there.")
NOT_A_CODE_GRANT = N_("Only a credential of the grant Authorization code is connected; Client credentials get their "
                      "token when a run needs it.")
NO_AUTHORIZATION_URL = N_("Fill in the authorization address.")
BAD_STATE = N_("This answer of the provider is not one Flowyard asked for, or it came too late. Connect again.")
MAY_NOT_CONNECT = N_("Only who manages the credential connects it.")

_locks: dict[tuple[int, str], threading.Lock] = {}
_locks_guard = threading.Lock()


class OAuthFailed(Exception):
    def __init__(self, key: str, values: dict[str, Any] | None = None) -> None:
        super().__init__(key)
        self.key, self.values = key, values or {}


def _send(*args: Any, **kwargs: Any) -> Any:
    from ..net import client as http

    return http.send(*args, **kwargs)


def redirect_uri(public_origin: str) -> str:
    return public_origin.rstrip("/") + CALLBACK


def _verifier_challenge() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def connect_url(db: Session, box: SecretBox, actor: User, credential: Credential, environment: str,
                public_origin: str, values: dict[str, Any]) -> str:
    """The provider's page to send `actor` to (OAuthFailed in words when it cannot be)."""
    if not access.may_manage(db, actor, credential):
        raise OAuthFailed(MAY_NOT_CONNECT)
    if values.get("grant") != "authorization_code":
        raise OAuthFailed(NOT_A_CODE_GRANT)
    if not public_origin:
        raise OAuthFailed(NO_PUBLIC_URL)
    address = str(values.get("authorization_url") or "").strip()
    if urlsplit(address).scheme not in ("http", "https"):
        raise OAuthFailed(NO_AUTHORIZATION_URL)
    verifier, challenge = _verifier_challenge()
    state = box.encrypt(json.dumps({"c": credential.id, "e": environment, "u": actor.id, "v": verifier,
                                    "t": int(time.time()) + STATE_MINUTES * 60}))
    asked = {"response_type": "code", "client_id": values.get("client_id") or "",
             "redirect_uri": redirect_uri(public_origin), "state": state, "code_challenge": challenge,
             "code_challenge_method": "S256", **({"scope": values["scope"]} if values.get("scope") else {})}
    return address + ("&" if "?" in address else "?") + urlencode(asked)


def read_state(box: SecretBox, state: Any, actor: User) -> dict[str, Any]:
    """The state Flowyard made for `actor`, in time; OAuthFailed(BAD_STATE) else."""
    try:
        found = json.loads(box.decrypt(str(state or "")))
    except (SecretBoxError, ValueError, TypeError):
        raise OAuthFailed(BAD_STATE) from None
    if not isinstance(found, dict) or found.get("u") != actor.id or int(found.get("t") or 0) < time.time() \
            or found.get("e") not in ("production", "uat"):
        raise OAuthFailed(BAD_STATE)
    return found


def allowed_hosts(db: Session) -> list[str]:
    """The internal hosts a token address may be on: those an admin allowed for HTTP Request (Settings → Runs);
    anything else internal is refused by the network guard, as a step's address is (review of the night, I1)."""
    from .. import instance_settings

    return instance_settings.http_allowed_hosts(db)


def lifetime(found: dict[str, Any]) -> timedelta:
    """How long a token lasts: as the provider says, else an hour (then renewed; review of the night, minor)."""
    seconds = found.get("expires_in")
    return timedelta(seconds=int(seconds)) if isinstance(seconds, (int, float)) and seconds > 0 \
        else timedelta(hours=1)


def _token_request(values: dict[str, Any], data: dict[str, str], name: str, allowed: Any = ()) -> dict[str, Any]:
    from ..net.client import RequestFailed

    address = str(values.get("token_url") or "").strip()

    def no_file(*_args: Any) -> Any:
        raise RequestFailed("file")

    body = {**data, "client_id": values.get("client_id") or "", "client_secret": values.get("client_secret") or ""}
    try:
        answer = _send("POST", address, params=[], headers=[("Accept", "application/json")], data=body,
                       timeout=TIMEOUT, allowed=list(allowed), form="json", to_file=no_file)
    except RequestFailed as failed:
        raise OAuthFailed(TOKEN_REFUSED, {"name": name, "detail": failed.kind}) from None
    found = answer.body if isinstance(answer.body, dict) else {}
    if answer.status >= 300 or not isinstance(found.get("access_token"), str) or not found["access_token"]:
        detail = found.get("error_description") or found.get("error") or f"HTTP {answer.status}"
        raise OAuthFailed(TOKEN_REFUSED, {"name": name, "detail": str(detail)[:200]})
    return found


def _fingerprint(values: dict[str, Any]) -> str:
    """What the tokens were got with: a token kept before the token address, the client, the grant or the scopes
    changed is never used (review of the night, minor)."""
    seen = "|".join(str(values.get(name) or "") for name in ("token_url", "client_id", "grant", "scope"))
    return hashlib.sha256(seen.encode()).hexdigest()[:32]


def sealed(box: SecretBox, token: str, values: dict[str, Any]) -> str:
    """The access token as kept: encrypted together with the fingerprint of the settings it was got with."""
    return box.encrypt(json.dumps({"t": token, "f": _fingerprint(values)}))


def _opened(box: SecretBox, kept: str, values: dict[str, Any]) -> str | None:
    """The kept token, or None when it was got with other settings."""
    found = box.decrypt(kept)
    try:
        sealed_one = json.loads(found)
    except ValueError:
        return found  # kept before the fingerprints
    if not isinstance(sealed_one, dict):
        return found
    return sealed_one.get("t") if sealed_one.get("f") == _fingerprint(values) else None


def _keep(db: Session, box: SecretBox, credential: Credential, environment: str, found: dict[str, Any],
          row: OAuthToken | None, by: int | None, values: dict[str, Any]) -> OAuthToken:
    now = utcnow()
    expires = now + lifetime(found)
    if row is None:
        row = OAuthToken(credential_id=credential.id, environment=environment, connected_by=by, connected_at=now,
                         access_token="")
        db.add(row)
    row.access_token = sealed(box, found["access_token"], values)
    if isinstance(found.get("refresh_token"), str) and found["refresh_token"]:
        row.refresh_token = box.encrypt(found["refresh_token"])  # a provider may keep the old one: it stays
    row.expires_at, row.updated_at = expires, now
    if by is not None:
        row.connected_by, row.connected_at = by, now
    db.flush()
    return row


def finish(db: Session, box: SecretBox, actor: User, state: Any, code: Any, public_origin: str,
           values_of: Any) -> Credential:
    """The provider's answer: the code changed for tokens, kept; the credential. `values_of(credential,
    environment)` reads its values."""
    found = read_state(box, state, actor)
    credential = db.get(Credential, found["c"])
    if credential is None or not access.may_manage(db, actor, credential):
        raise OAuthFailed(BAD_STATE)
    if not isinstance(code, str) or not code or len(code) > 4096:
        raise OAuthFailed(TOKEN_REFUSED, {"name": credential.name, "detail": "no code"})
    values = values_of(credential, found["e"])
    tokens = _token_request(values, {"grant_type": "authorization_code", "code": code,
                                     "redirect_uri": redirect_uri(public_origin), "code_verifier": found["v"]},
                            credential.name, allowed_hosts(db))
    row = db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential.id,
                                             OAuthToken.environment == found["e"]))
    _keep(db, box, credential, found["e"], tokens, row, actor.id, values)
    return credential


def _lock(credential_id: int, environment: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault((credential_id, environment), threading.Lock())


def access_token(db: Session, box: SecretBox, credential: Credential, values: dict[str, Any], environment: str,
                 now: datetime | None = None) -> str:
    """A token a run sends (StepFailed in words when there is none): the one kept while it lasts, else a new one by
    the refresh token, or by client credentials."""
    with _lock(credential.id, environment):
        row = db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential.id,
                                                 OAuthToken.environment == environment))
        moment = now or utcnow()
        try:
            current = _opened(box, row.access_token, values) if row is not None else None
            if current is not None and (row.expires_at is None or row.expires_at - EARLY > moment):
                return current
            if row is not None and current is None and values.get("grant") != "client_credentials":
                raise StepFailed(NOT_CONNECTED, name=credential.name)  # got with other settings: connect again
            if values.get("grant") == "client_credentials":
                data = {"grant_type": "client_credentials", **({"scope": values["scope"]} if values.get("scope") else {})}
            elif row is not None and row.refresh_token:
                data = {"grant_type": "refresh_token", "refresh_token": box.decrypt(row.refresh_token)}
            else:
                raise StepFailed(NOT_CONNECTED, name=credential.name)
            got = _token_request(values, data, credential.name, allowed_hosts(db))
            _keep(db, box, credential, environment, got, row, None, values)
            db.commit()  # another run sees it at once
            return got["access_token"]
        except OAuthFailed as failed:
            raise StepFailed(failed.key, **failed.values) from None
        except SecretBoxError:
            raise StepFailed(NOT_CONNECTED, name=credential.name) from None


def status(db: Session, credential: Credential) -> dict[str, dict[str, Any]]:
    """Per environment: who connected it and when, until when its token lasts (never a token)."""
    found = {}
    for row in db.scalars(select(OAuthToken).where(OAuthToken.credential_id == credential.id)):
        person = db.get(User, row.connected_by) if row.connected_by else None
        found[row.environment] = {"connected_at": row.connected_at, "by": person.name if person else "",
                                  "expires_at": row.expires_at, "refreshable": bool(row.refresh_token)}
    return found
