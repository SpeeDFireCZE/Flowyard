# SPDX-License-Identifier: AGPL-3.0-or-later
"""A test of the connection to an OpenID Connect provider (plan 68; the owner, 8. 12.: an SSO provider set up by
trying it). Check by check, with the values of the provider's form, through the sign-in's own calls (oidc.py: the
timeouts, the internal address, https), never cached:

1. discovery: the provider's discovery document answers and names its endpoints, protected;
2. issuer: the issuer it names is the one given;
3. keys: its signing keys (JWKS) load;
4. client: the token endpoint does not refuse the client ID and secret (a client-credentials request: 401, or
   invalid_client, refuses them; any other answer, a grant the client may not use too, means it knows them);
5. redirect: its page of sign-in takes the redirect address (only for a provider already saved: a new one has no
   address yet); 400 refuses it, 2xx and 3xx take it, anything else cannot be told.

Checks 1-4 decide whether the test saves (passed). No message holds the client secret: a provider's answer that
echoes it shows "••••"."""
from __future__ import annotations

import dataclasses
import secrets
from typing import Any
from urllib.parse import quote, quote_plus, urlencode

import httpx
from joserfc.errors import JoseError
from joserfc.jwk import KeySet

from ..i18n_keys import N_
from ..models import OidcProvider
from . import oidc

DISCOVERY_OK = N_("The provider answers at {address}.")
DISCOVERY_FAILED = N_("The provider does not answer at {address}: {reason}")
DISCOVERY_INCOMPLETE = N_("The provider's discovery is not usable: {reason}")
ISSUER_OK = N_("The issuer matches: {issuer}.")
ISSUER_OTHER = N_("The provider names another issuer: {found}. Enter that one.")
KEYS_OK = N_("The provider's signing keys load.")
KEYS_FAILED = N_("The provider's signing keys do not load: {reason}")
CLIENT_OK = N_("The provider accepts the client ID and secret.")
CLIENT_REFUSED = N_("The provider does not accept the client ID and secret.")
CLIENT_FAILED = N_("The token endpoint did not answer as it should: {reason}")
REDIRECT_OK = N_("The provider accepts the redirect address {address}.")
REDIRECT_REFUSED = N_("The provider does not accept the redirect address {address}: add it to the client there.")
REDIRECT_UNKNOWN = N_("Whether the provider accepts the redirect address {address} could not be told: it answered "
                      "{status}.")
SAVING = ("discovery", "issuer", "keys", "client")


@dataclasses.dataclass(frozen=True)
class Check:
    """One check: its key, whether it passed (None: it could not be told), its message key and values."""
    key: str
    ok: bool | None
    message: str
    values: dict[str, Any] = dataclasses.field(default_factory=dict)


def passed(checks: list[Check]) -> bool:
    """Whether the checks that decide a save (the discovery, the issuer, the keys, the client) all passed."""
    done = {one.key: one.ok for one in checks}
    return all(done.get(key) is True for key in SAVING)


def _hidden(text: str, secret: str | None, limit: int) -> str:
    """`text` cut to `limit` characters, the client secret in it shown as "••••", as it is and in the forms it travels
    in (a form's body, Basic auth's parts: review of plan 68, M3); hidden before the cut, which would otherwise leave a
    piece of it."""
    for form in (secret, quote_plus(secret), quote(secret, safe="")) if secret else ():
        text = text.replace(form, "••••")
    return text[:limit]


def _check_issuer(provider: OidcProvider, found: dict[str, Any]) -> Check:
    named = found.get("issuer")
    if named == provider.issuer:
        return Check("issuer", True, ISSUER_OK, {"issuer": provider.issuer})
    return Check("issuer", False, ISSUER_OTHER, {"found": str(named)[:300]})


def _check_keys(provider: OidcProvider, found: dict[str, Any], secret: str | None) -> Check:
    try:
        KeySet.import_key_set(oidc._get(found["jwks_uri"], "JWKS", provider=provider))  # type: ignore[arg-type]
    except (oidc.Unavailable, JoseError, ValueError, TypeError, KeyError) as error:
        return Check("keys", False, KEYS_FAILED, {"reason": _hidden(str(error), secret, 300)})
    return Check("keys", True, KEYS_OK)


def _error_code(answer: httpx.Response) -> Any:
    """The OAuth error a JSON answer names, such as invalid_client; None without one."""
    if not answer.headers.get("content-type", "").startswith("application/json"):
        return None
    try:
        return answer.json().get("error")
    except (ValueError, AttributeError):  # no JSON, or JSON that is no object
        return None


def _check_client(provider: OidcProvider, found: dict[str, Any], secret: str | None) -> Check:
    body = {"grant_type": "client_credentials", "client_id": provider.client_id}
    auth = oidc.client_authentication(provider, found, secret, body)
    routed, added = oidc._route(provider, found["token_endpoint"])
    try:
        with oidc._client() as client:
            answer = client.post(routed, data=body, auth=auth, headers={**added, "Accept": "application/json"})
    except httpx.HTTPError as error:
        reason = f"{type(error).__name__}: {_hidden(str(error), secret, 200)}"
        return Check("client", False, CLIENT_FAILED, {"reason": reason})
    if answer.status_code == 401 or _error_code(answer) == "invalid_client":
        return Check("client", False, CLIENT_REFUSED)
    if answer.status_code >= 500:
        reason = f"{answer.status_code}: {_hidden(answer.text, secret, 200)}"
        return Check("client", False, CLIENT_FAILED, {"reason": reason})
    return Check("client", True, CLIENT_OK)


def _check_redirect(provider: OidcProvider, found: dict[str, Any], redirect_uri: str) -> Check:
    verifier = secrets.token_urlsafe(48)
    params = {"response_type": "code", "client_id": provider.client_id, "redirect_uri": redirect_uri,
              "scope": provider.scopes or "openid", "state": secrets.token_urlsafe(16),
              "code_challenge": oidc._challenge(verifier), "code_challenge_method": "S256"}
    endpoint = found["authorization_endpoint"]
    routed, added = oidc._route(provider, endpoint + ("&" if "?" in endpoint else "?") + urlencode(params))
    values = {"address": redirect_uri}
    try:
        with oidc._client() as client:
            answer = client.get(routed, headers=added)
    except httpx.HTTPError as error:
        return Check("redirect", None, REDIRECT_UNKNOWN, {**values, "status": type(error).__name__})
    if answer.status_code == 400:
        return Check("redirect", False, REDIRECT_REFUSED, values)
    if 200 <= answer.status_code < 400:
        return Check("redirect", True, REDIRECT_OK, values)
    return Check("redirect", None, REDIRECT_UNKNOWN, {**values, "status": answer.status_code})


def check_connection(provider: OidcProvider, client_secret: str | None, redirect_uri: str | None) -> list[Check]:
    """The checks of the module's docstring, in order; after a discovery that fails, none more."""
    discovery = oidc.discovery_address(provider)
    address = oidc._route(provider, discovery)[0]
    try:
        found = oidc._get(discovery, "discovery", provider=provider)
    except oidc.Unavailable as error:
        return [Check("discovery", False, DISCOVERY_FAILED,
                      {"address": address, "reason": _hidden(str(error), client_secret, 300)})]
    problem = oidc.endpoints_problem(provider, found)
    if problem:
        return [Check("discovery", False, DISCOVERY_INCOMPLETE, {"reason": problem})]
    checks = [Check("discovery", True, DISCOVERY_OK, {"address": address}), _check_issuer(provider, found),
              _check_keys(provider, found, client_secret), _check_client(provider, found, client_secret)]
    if redirect_uri:
        checks.append(_check_redirect(provider, found, redirect_uri))
    return checks
