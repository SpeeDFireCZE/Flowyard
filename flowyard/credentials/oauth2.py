# SPDX-License-Identifier: AGPL-3.0-or-later
"""A generic OAuth2 credential (plan 45; the owner chose it on 4. 12.; spec 2026-12-05 OAuth2).

- Its values: the grant (authorization_code or client_credentials), the authorization and token addresses, the
  client's id and secret, the scopes. Its hosts: where the access token may go (as a bearer token's).
- **Authorization code:** Connect (one who manages the credential, per environment) goes to the provider's page with
  a state Flowyard encrypted (who, which credential and environment, until when, the PKCE verifier), good for one way
  back to /credentials/oauth2/callback; the code is changed for tokens at the token address (the client's id and secret
  in the body, the verifier). The tokens are kept encrypted in oauth_tokens, in Flowyard also when the credential's
  values are in a vault; a run takes the access token and, a minute before it runs out, a new one with the refresh token.
- **Client credentials:** no Connect; a run gets a token at the token address when it has none or it ran out.
- UAT that uses production's values uses production's tokens too: they are kept under the environment the values are of.
- The token address goes through the network guard as a step's address: an internal one only when an admin
  allowed its host for HTTP Request (Settings → Runs; review of the night, I1). Nothing of the database is held while it
  answers, and what it says is shown without what it was sent."""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import logging
import secrets
import threading
import time
from collections.abc import Iterable
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import instance_settings
from ..engine import StepFailed
from ..i18n_keys import N_
from ..models import Credential, OAuthToken, User, utcnow
from ..net import client as http
from ..net.hosts import is_web_address
from ..secret_box import SecretBox, SecretBoxError
from .runtime import Values, mask, request_failed

log = logging.getLogger("flowyard.credentials")

CALLBACK = "/credentials/oauth2/callback"
STATE_MINUTES = 15
EARLY = timedelta(seconds=60)  # a token this close to its end is renewed first
TIMEOUT = 20
LONGEST = 366 * 86_400  # seconds: a token that lasts "for ever" is looked at once a year
SETTINGS = ("token_url", "client_id", "grant", "scope")  # what the tokens were got with

NOT_CONNECTED = N_("The credential “{name}” is not connected yet: open it and choose Connect.")
TOKEN_REFUSED = N_("The provider of “{name}” gave no token: {detail}")
TOKEN_NOT_ASKED = N_("The provider of “{name}” gave no token: {why_said}")
NO_PUBLIC_URL = N_("Connecting needs Flowyard's public address (FLOWYARD_PUBLIC_URL): the provider sends you back "
                   "there.")
NOT_A_CODE_GRANT = N_("Only a credential of the grant Authorization code is connected; Client credentials get their "
                      "token when a run needs it.")
NO_AUTHORIZATION_URL = N_("Fill in the authorization address.")
BAD_STATE = N_("This answer of the provider is not one Flowyard asked for, or it came too late. Connect again.")

_locks: dict[tuple[int, str], threading.Lock] = {}
_used: dict[str, float] = {}  # the states that came back (their verifiers), until they end
_guard = threading.Lock()


class OAuthFailed(Exception):
    def __init__(self, key: str, values: dict[str, Any] | None = None) -> None:
        super().__init__(key)
        self.key, self.values = key, values or {}


def redirect_uri(public_origin: str) -> str:
    return public_origin.rstrip("/") + CALLBACK


def _verifier_challenge() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def connect_url(box: SecretBox, actor: User, credential_id: int, public_origin: str, values: Values) -> str:
    """The provider's page to send `actor` to, who manages the credential; OAuthFailed in words when it cannot be."""
    if values.get("grant") != "authorization_code":
        raise OAuthFailed(NOT_A_CODE_GRANT)
    if not public_origin:
        raise OAuthFailed(NO_PUBLIC_URL)
    address = str(values.get("authorization_url") or "").strip()
    if not is_web_address(address):
        raise OAuthFailed(NO_AUTHORIZATION_URL)
    verifier, challenge = _verifier_challenge()
    state = box.encrypt(json.dumps({"c": credential_id, "e": values.environment, "u": actor.id, "v": verifier,
                                    "t": int(time.time()) + STATE_MINUTES * 60}))
    asked = {"response_type": "code", "client_id": values.get("client_id") or "",
             "redirect_uri": redirect_uri(public_origin), "state": state, "code_challenge": challenge,
             "code_challenge_method": "S256", **({"scope": values["scope"]} if values.get("scope") else {})}
    return address + ("&" if "?" in address else "?") + urlencode(asked)


@dataclasses.dataclass(frozen=True)
class Back:
    """A person back from the provider: which credential and environment they connect, and the verifier of it."""

    credential_id: int
    environment: str
    verifier: str


def take_state(box: SecretBox, state: Any, actor: User) -> Back:
    """What the state Flowyard made for `actor` says, once and in time; OAuthFailed(BAD_STATE) else. One that came back
    a dozen times asked the provider as often, all at once (audit of 24. 12. 2026)."""
    try:
        found = json.loads(box.decrypt(str(state or "")))
    except (SecretBoxError, ValueError, TypeError):
        raise OAuthFailed(BAD_STATE) from None
    now = time.time()
    if not isinstance(found, dict) or found.get("u") != actor.id or int(found.get("t") or 0) < now \
            or found.get("e") not in ("production", "uat"):
        raise OAuthFailed(BAD_STATE)
    with _guard:
        for old in [one for one, until in _used.items() if until < now]:
            del _used[old]
        if found["v"] in _used:
            raise OAuthFailed(BAD_STATE)
        _used[found["v"]] = found["t"]
    return Back(found["c"], found["e"], found["v"])


def lifetime(found: dict[str, Any]) -> timedelta:
    """How long a token lasts: as the provider says, some as text; else an hour (then renewed; review of the night,
    minor)."""
    try:
        seconds = int(float(found.get("expires_in") or 0))
    except (TypeError, ValueError, OverflowError):
        seconds = 0
    return timedelta(seconds=min(seconds, LONGEST)) if seconds > 0 else timedelta(hours=1)


def _token_request(values: Values, data: dict[str, str], allowed: list[str]) -> dict[str, Any]:
    """The provider's answer to `data` with a token in it. `allowed`: the internal hosts an admin allowed for HTTP
    Request; anything else internal is refused by the network guard, as a step's address is (review of the night, I1)."""
    body = {**data, "client_id": values.get("client_id") or "", "client_secret": values.get("client_secret") or ""}
    sent = [body[name] for name in ("client_secret", "refresh_token", "code", "code_verifier") if len(body.get(name, "")) > 2]
    try:
        answer = http.send("POST", str(values.get("token_url") or "").strip(), params=[],
                           headers=[("Accept", "application/json")], data=body, timeout=TIMEOUT, allowed=allowed,
                           form="json", follow=False)
    except http.RequestFailed as failed:
        raise OAuthFailed(TOKEN_NOT_ASKED, {"name": values.name, **request_failed(failed, sent).said()}) from None
    found = answer.fields
    if answer.status >= 300 or not isinstance(found.get("access_token"), str) or not found["access_token"]:
        detail = found.get("error_description") or found.get("error") or f"HTTP {answer.status}"
        raise OAuthFailed(TOKEN_REFUSED, {"name": values.name, "detail": mask(str(detail), sent)[:200]})
    return found


def _fingerprint(values: dict[str, Any]) -> str:
    """What the tokens were got with (SETTINGS): kept with the token, so one got before they changed is never used
    (review of the night, minor), also when they changed in the vault itself."""
    return hashlib.sha256("|".join(str(values.get(name) or "") for name in SETTINGS).encode()).hexdigest()[:32]


def sealed(box: SecretBox, token: str, values: dict[str, Any]) -> str:
    """The access token as kept: encrypted together with the fingerprint of the settings it was got with."""
    return box.encrypt(json.dumps({"t": token, "f": _fingerprint(values)}))


def _opened(box: SecretBox, kept: str, values: dict[str, Any]) -> str | None:
    """The kept token, or None when it was got with other settings."""
    found = json.loads(box.decrypt(kept))
    return found["t"] if found["f"] == _fingerprint(values) else None


def _row(db: Session, credential_id: int, environment: str) -> OAuthToken | None:
    return db.scalar(select(OAuthToken).where(OAuthToken.credential_id == credential_id,
                                              OAuthToken.environment == environment))


def _keep(database: Any, box: SecretBox, credential_id: int, values: Values, found: dict[str, Any],
          by: int | None = None) -> None:
    """The tokens of the provider's answer, tried again while the database is away for a moment: a refresh token is often
    good for one use, so an answer lost ends the connection. `by`: who connected it, anew: nothing of the former account
    or provider stays."""
    def write(db: Session) -> None:
        now, row = utcnow(), _row(db, credential_id, values.environment)
        if row is None:
            if db.get(Credential, credential_id) is None:
                return  # deleted meanwhile
            row = OAuthToken(credential_id=credential_id, environment=values.environment, connected_by=by, connected_at=now)
            db.add(row)
        row.access_token, row.expires_at = sealed(box, found["access_token"], values), now + lifetime(found)
        if isinstance(found.get("refresh_token"), str) and found["refresh_token"]:
            row.refresh_token = box.encrypt(found["refresh_token"])
        elif by is not None:  # a renewal that brings none goes on with the one there is
            row.refresh_token = None
        if by is not None:
            row.connected_by, row.connected_at = by, now

    database.insist(write)


def _lock(credential_id: int, environment: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault((credential_id, environment), threading.Lock())


def finish(database: Any, box: SecretBox, actor_id: int, back: Back, code: str, public_origin: str,
           values: Values) -> None:
    """The provider's answer: the code changed for tokens, and they are kept; after a renewal under way, whose tokens are
    the former account's."""
    if len(code) > 4096:
        raise OAuthFailed(BAD_STATE)
    with database.session() as db:
        allowed = instance_settings.http_allowed_hosts(db)
    tokens = _token_request(values, {"grant_type": "authorization_code", "code": code,
                                     "redirect_uri": redirect_uri(public_origin), "code_verifier": back.verifier}, allowed)
    with _lock(back.credential_id, values.environment):
        _keep(database, box, back.credential_id, values, tokens, by=actor_id)


def access_token(database: Any, box: SecretBox, credential_id: int, values: Values) -> str:
    """A token a run sends (StepFailed in words when there is none): the one kept while it lasts, else a new one by
    the refresh token, or by client credentials."""
    with _lock(credential_id, values.environment):
        def kept(db: Session) -> tuple[OAuthToken | None, list[str]]:
            row, allowed = _row(db, credential_id, values.environment), instance_settings.http_allowed_hosts(db)
            db.expunge_all()
            return row, allowed

        row, allowed = database.insist(kept)
        try:
            current = _opened(box, row.access_token, values) if row is not None else None
            if current is not None and (row.expires_at is None or row.expires_at - EARLY > utcnow()):
                return current
            if values.get("grant") == "client_credentials":
                data = {"grant_type": "client_credentials", **({"scope": values["scope"]} if values.get("scope") else {})}
            elif current is not None and row.refresh_token:
                data = {"grant_type": "refresh_token", "refresh_token": box.decrypt(row.refresh_token)}
            else:  # never connected, or with other settings
                raise StepFailed(NOT_CONNECTED, name=values.name)
            got = _token_request(values, data, allowed)
        except OAuthFailed as failed:
            raise StepFailed(failed.key, **failed.values) from None
        except SecretBoxError:
            raise StepFailed(NOT_CONNECTED, name=values.name) from None
        _keep(database, box, credential_id, values, got)
        return got["access_token"]


def disconnect(db: Session, credential_id: int, environments: Iterable[str]) -> None:
    """The tokens of the environments forgotten: they were got with settings that changed, or have no values any more."""
    db.execute(delete(OAuthToken).where(OAuthToken.credential_id == credential_id,
                                        OAuthToken.environment.in_(list(environments)))
               .execution_options(synchronize_session=False))


def status(db: Session, credential: Credential) -> dict[str, dict[str, Any]]:
    """Per environment: who connected it and when, until when its token lasts, whether it `lasts` (it can be renewed when
    it does not); never a token."""
    found = {}
    for row in db.scalars(select(OAuthToken).where(OAuthToken.credential_id == credential.id)):
        person = db.get(User, row.connected_by) if row.connected_by else None
        found[row.environment] = {"connected_at": row.connected_at, "by": person.name if person else "",
                                  "expires_at": row.expires_at,
                                  "lasts": bool(row.refresh_token) or row.expires_at is None
                                  or row.expires_at > utcnow()}
    return found
