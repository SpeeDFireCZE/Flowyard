# SPDX-License-Identifier: AGPL-3.0-or-later
"""Signing in through OpenID Connect providers (design of sign-in through LDAP and OpenID Connect,
S2, S3, S12; plan 05, Task 4).

- metadata() reads a provider's discovery document (cached for METADATA_LIFETIME seconds); its
  issuer must be the provider's.
- authorization_url() is where the browser goes: the authorization code flow with PKCE (S256), a
  state and a nonce.
- complete() exchanges the code (with the verifier and the client's secret), checks the ID token -
  signature against the provider's JWKS (fetched again once when the token names an unknown key),
  iss, aud (and azp with more audiences), exp, iat and the nonce - and asks userinfo for what the
  token leaves out (email, email_verified, the groups claim). It gives an external.Identity; the
  account rules are flowyard.auth.external's.
- The nonce, verifier and the page to go back to wait in this process's memory under the state for
  LOGIN_LIFETIME seconds, taken once and only by the browser that started (Ruling R2 of plan 05): a
  replayed, forged or old state finds nothing.
- Every request to a provider waits TIMEOUT seconds for a connection and for each piece of an answer;
  whatever goes wrong there is Unavailable, a token that is not to be trusted Invalid. The sign-in
  page says both in one general sentence (S5.3); the detail goes to the log.
- A provider's certificate may come from any authority the system knows (SSL_CERT_FILE, the company's own) or certifi.
- An internal address (the owner, 3. 12.: Keycloak behind Traefik in the same Kubernetes, inside only http): the
  server's calls (the discovery, the token, the keys, userinfo) go to it, with the public Host, X-Forwarded-Host and
  X-Forwarded-Proto, so the proxy finds the provider and the provider names its public addresses; the browser and
  the tokens keep the public issuer. http goes only to that address.
"""
from __future__ import annotations

import base64
import contextlib
import copy
import dataclasses
import functools
import hashlib
import logging
import secrets
import ssl
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote_plus, urlencode, urlsplit, urlunsplit

import certifi
import httpx
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import JWKRegistry, KeySet

from .. import accounts, masking
from ..models import OidcProvider
from ..net.guard import DEFAULT_PORTS
from ..strict_json import whole
from ..text_keys import has_control_characters
from ..whole_numbers import is_number
from . import external
from .checks import secure

log = logging.getLogger("flowyard.auth.oidc")

TIMEOUT = 5.0  # seconds to connect to a provider and to wait for the next piece of its answer
METADATA_LIFETIME = 600.0
FAILURE_LIFETIME = 30.0  # a provider that did not answer is not asked again for this long (review M6)
LOGIN_LIFETIME = 600.0
LOGIN_MAX = 10_000
LEEWAY = 60  # seconds of clock difference allowed for exp and iat
DISCOVERY_PATH = "/.well-known/openid-configuration"
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
TRANSPORT: httpx.BaseTransport | None = None  # the tests put the fake provider here
now = time.monotonic  # the clock of the memory (tests move it)
wall = time.time  # the clock of the tokens


class Unavailable(Exception):
    """The provider did not answer as it should (no connection, an error, an answer that is no JSON). `status`: the
    HTTP status it answered with, None when it did not answer (notifications tell a refused code from a provider
    that is down; plan 31)."""

    def __init__(self, message: str, *, status: int | None = None, source: str = "") -> None:
        super().__init__(message)
        self.status, self.source = status, source


class Invalid(Exception):
    """An answer of the provider that is not to be trusted (the issuer of the discovery, the token)."""


@functools.cache
def _trusted() -> ssl.SSLContext:
    """Whose certificates a provider may have: httpx alone takes certifi's list only, and a provider behind the
    company's own authority was refused on a server that trusts it."""
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, transport=TRANSPORT, follow_redirects=False, verify=_trusted())


@contextlib.contextmanager
def _answering(what: str) -> Iterator[None]:
    """A call to the provider: whatever keeps it from an answer is Unavailable - an address its discovery names that is
    none and an answer nested ten thousand deep too (each was a 500; audit of 24. 12. 2026)."""
    try:
        yield
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, RecursionError) as error:
        raise Unavailable(f"the {what} did not answer: {type(error).__name__}: {str(error)[:200]}") from None


def hidden(text: str, provider: OidcProvider, secret: str | None) -> str:
    """`text` with the client secret hidden, also in Basic auth's base64 (review of plan 68, M3). Before any cut, which
    would leave a piece of it."""
    if not secret:
        return text
    basic = base64.b64encode(f"{quote_plus(provider.client_id)}:{quote_plus(secret)}".encode()).decode()
    return masking.hide(text, [secret, basic])


def _json(response: httpx.Response, what: str, said: str | None = None) -> dict[str, Any]:
    """The object of an answer; `said`: its text as an error may show it."""
    if response.status_code != 200:
        raise Unavailable(f"the {what} answered {response.status_code}: {(said or response.text)[:200]}",
                          status=response.status_code, source=what)
    try:
        found = response.json()
    except ValueError:
        raise Unavailable(f"the {what} answered no JSON") from None
    if not isinstance(found, dict):
        raise Unavailable(f"the {what} answered no JSON object")
    return found


def _origin(url: str) -> tuple[str, str]:
    """(scheme, host[:port]) in lower case, a scheme's own port left out: https://idp:443 is https://idp (review of
    3. 12., 5)."""
    parts = urlsplit(url)
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    host = f"[{host}]" if ":" in host else host
    return scheme, host if port in (None, DEFAULT_PORTS.get(scheme)) else f"{host}:{port}"


def issuer_at(internal: str) -> str:
    """The issuer a provider names in its discovery at an internal address with its path (plan 68: only the internal
    address given). Asked as it is, with no Host of a public address (none is known yet): a provider that knows its
    public address names it. Unavailable when it does not answer, Invalid when it names none."""
    issuer = _get(internal.rstrip("/") + DISCOVERY_PATH, "discovery", provider=None).get("issuer")
    if not isinstance(issuer, str) or not issuer:
        raise Invalid("the discovery names no issuer")
    return issuer


def _route(provider: OidcProvider, url: str) -> tuple[str, dict[str, str]]:
    """Where a call of the server to `url` goes, and the headers it adds: with an internal address, an address of
    the public issuer goes to the internal one (an address the provider names there already stays), with the public
    Host, X-Forwarded-Host and X-Forwarded-Proto; any other address goes as it is."""
    internal = provider.internal_url
    if not internal:
        return url, {}
    public = urlsplit(provider.issuer)
    headers = {"Host": public.netloc, "X-Forwarded-Host": public.netloc, "X-Forwarded-Proto": public.scheme}
    origin = _origin(url)
    if origin == _origin(provider.issuer):
        target, inner = urlsplit(url), urlsplit(internal)
        return urlunsplit((inner.scheme, inner.netloc, target.path, target.query, "")), headers
    if origin == _origin(internal):
        return url, headers
    return url, {}


def _get(url: str, what: str, *, provider: OidcProvider | None,
         headers: dict[str, str] | None = None) -> dict[str, Any]:
    """`provider` None: `url` is asked as it is (no provider is known yet, issuer_at)."""
    with _answering(what):
        routed, added = (url, {}) if provider is None else _route(provider, url)
        with _client() as client:
            return _json(client.get(routed, headers={**added, **(headers or {})}), what)


# --- the discovery and the keys, cached ----------------------------------------------------------------

_cache: dict[str, tuple[float, dict[str, Any] | Exception]] = {}
_asking: dict[str, threading.Lock] = {}
_cache_lock = threading.Lock()


def _held(key: str, fresh: bool) -> dict[str, Any] | None:
    """What is kept under the key and still good; a kept failure is raised (a new one each time: the one kept would
    grow by the traceback of everybody who gets it)."""
    until, found = _cache.get(key, (0.0, None))
    if found is None or until <= now() or (fresh and isinstance(found, dict)):
        return None
    if isinstance(found, Exception):
        raise copy.copy(found)
    return found


def _cached(key: str, fetch: Any, *, fresh: bool = False) -> dict[str, Any]:
    """What fetch() gives, kept METADATA_LIFETIME seconds; a failure is kept FAILURE_LIFETIME seconds,
    so a provider that does not answer holds no worker for every anonymous start (review M6). One asks
    at a time; the others take what it got."""
    if (found := _held(key, fresh)) is not None:
        return found
    with _cache_lock:
        asking = _asking.setdefault(key, threading.Lock())
    waited = asking.locked()
    with asking:
        if (found := _held(key, fresh and not waited)) is not None:
            return found
        try:
            found = fetch()
        except (Unavailable, Invalid) as error:
            _cache[key] = (now() + FAILURE_LIFETIME, copy.copy(error))
            raise
        _cache[key] = (now() + METADATA_LIFETIME, found)
        return found


def _protected(url: str, provider: OidcProvider | None) -> bool:
    """https, http to this computer (as for the issuer: a provider of tests), or, for a call of the server to `provider`,
    what goes to its internal address (chosen by an admin: inside their cluster)."""
    if secure(url):
        return True
    try:
        return provider is not None and bool(provider.internal_url) and \
            _origin(_route(provider, url)[0]) == _origin(provider.internal_url)
    except ValueError:  # no address at all
        return False


def discovery_address(provider: OidcProvider) -> str:
    return provider.issuer.rstrip("/") + DISCOVERY_PATH


def endpoints_problem(provider: OidcProvider, found: dict[str, Any]) -> str | None:
    """What is wrong with the endpoints a discovery names, or None: a missing one, or one not protected (the
    browser's page always; the server's calls also to the internal address)."""
    missing = [name for name in ("authorization_endpoint", "token_endpoint", "jwks_uri")
               if not isinstance(found.get(name), str)]
    if missing:
        return f"the discovery has no {', '.join(missing)}"
    plain = [name for name in ("authorization_endpoint", "token_endpoint", "jwks_uri", "userinfo_endpoint")
             if isinstance(found.get(name), str)
             and not _protected(found[name], None if name == "authorization_endpoint" else provider)]
    if plain:  # the code, the client secret and the tokens travel only protected (review M7)
        return f"the discovery names {', '.join(plain)} without https"
    return None


def metadata(provider: OidcProvider) -> dict[str, Any]:
    """The provider's discovery document; Invalid when it names another issuer or lacks an endpoint."""
    def fetch() -> dict[str, Any]:
        found = _get(discovery_address(provider), "discovery", provider=provider)
        if found.get("issuer") != provider.issuer:
            raise Invalid(f"the discovery names the issuer {str(found.get('issuer'))[:200]!r}")
        problem = endpoints_problem(provider, found)
        if problem:
            raise Invalid(problem)
        return found

    return _cached(f"metadata {provider.issuer} {provider.internal_url or ''}", fetch)


def key_set(document: dict[str, Any]) -> KeySet:
    """The provider's keys; one of a kind nobody here knows is left out (RFC 7517, 5): it refused everybody, though the
    tokens were signed by another. Invalid when none is left."""
    keys, given = [], document.get("keys")
    for one in given if isinstance(given, list) else []:
        with contextlib.suppress(JoseError, ValueError, TypeError, KeyError, AttributeError):
            keys.append(JWKRegistry.import_key(one))
    if not keys:
        raise Invalid("the JWKS has no key that can be read")
    return KeySet(keys)


def _keys(provider: OidcProvider, found: dict[str, Any], *, fresh: bool) -> KeySet:
    return key_set(_cached(f"jwks {found['jwks_uri']} {provider.internal_url or ''}",
                           lambda: _get(found["jwks_uri"], "JWKS", provider=provider), fresh=fresh))


# --- the way there --------------------------------------------------------------------------------------

def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def new_secrets() -> tuple[str, str, str]:
    """(state, nonce, code verifier): random, one sign-in each."""
    return secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(48)


def authorization_url(provider: OidcProvider, *, state: str, nonce: str, code_verifier: str, redirect_uri: str,
                      login_hint: str | None = None) -> str:
    """The provider's page of sign-in; `login_hint`: the address typed on Flowyard's page (one sign-in
    form, plan 15), so the person need not type it again."""
    endpoint = metadata(provider)["authorization_endpoint"]
    params = {"response_type": "code", "client_id": provider.client_id, "redirect_uri": redirect_uri,
              "scope": provider.scopes, "state": state, "nonce": nonce, "code_challenge": _challenge(code_verifier),
              "code_challenge_method": "S256"}
    if login_hint:
        params["login_hint"] = login_hint
    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(params)


# --- the way back ---------------------------------------------------------------------------------------

def client_authentication(provider: OidcProvider, found: dict[str, Any], client_secret: str | None,
                          body: dict[str, str]) -> tuple[str, str] | None:
    """How the client signs in at the token endpoint: HTTP Basic when the provider takes it (each part form-urlencoded
    first, RFC 6749 2.3.1, review M8), else the secret in `body` (changed in place)."""
    if not client_secret:
        return None
    methods = found.get("token_endpoint_auth_methods_supported")
    if not isinstance(methods, list) or not methods or "client_secret_basic" in methods:
        return quote_plus(provider.client_id), quote_plus(client_secret)
    body["client_secret"] = client_secret
    return None


def _exchange(provider: OidcProvider, found: dict[str, Any], *, code: str, code_verifier: str, redirect_uri: str,
              client_secret: str | None) -> dict[str, Any]:
    body = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "code_verifier": code_verifier, "client_id": provider.client_id}
    with _answering("token endpoint"):
        auth = client_authentication(provider, found, client_secret, body)
        routed, added = _route(provider, found["token_endpoint"])
        with _client() as client:
            response = client.post(routed, data=body, auth=auth, headers={**added, "Accept": "application/json"})
        answer = _json(response, "token endpoint", hidden(response.text, provider, client_secret))
    if not isinstance(answer.get("id_token"), str):
        raise Invalid("the token endpoint sent no ID token")
    return answer


def _decode(provider: OidcProvider, token: str, found: dict[str, Any]) -> dict[str, Any]:
    """The claims of a token signed by one of the provider's keys; a key it does not know yet makes
    it fetch the JWKS again, once (the provider may have rotated its keys)."""
    for fresh in (False, True):
        try:
            return dict(jwt.decode(token, _keys(provider, found, fresh=fresh), algorithms=list(ALGORITHMS)).claims)
        except InvalidKeyIdError:
            if fresh:
                raise Invalid("the ID token is signed by a key the provider does not have") from None
        except (JoseError, ValueError, TypeError, RecursionError) as error:
            raise Invalid(f"the ID token is not valid: {type(error).__name__}: {error}") from None
    raise Invalid("the ID token cannot be read")  # pragma: no cover - the loop returns or raises


def _check(claims: dict[str, Any], provider: OidcProvider, nonce: str) -> None:
    moment = wall()
    audience = claims.get("aud")
    audiences = [audience] if isinstance(audience, str) else audience if isinstance(audience, list) else []
    problems = []
    if claims.get("iss") != provider.issuer:
        problems.append("iss")
    if provider.client_id not in audiences or (len(audiences) > 1 and claims.get("azp") != provider.client_id):
        problems.append("aud")
    if not is_number(claims.get("exp")) or claims["exp"] < moment - LEEWAY:
        problems.append("exp")
    if not is_number(claims.get("iat")) or claims["iat"] > moment + LEEWAY:
        problems.append("iat")
    if not isinstance(claims.get("nonce"), str) \
            or not secrets.compare_digest(claims["nonce"].encode(errors="surrogatepass"), nonce.encode()):
        problems.append("nonce")
    # one no database can write is refused, never made another's (half of a character)
    if not isinstance(claims.get("sub"), str) or not claims["sub"] or has_control_characters(claims["sub"]) \
            or whole(claims["sub"]) != claims["sub"]:
        problems.append("sub")
    if problems:
        raise Invalid(f"the ID token's {', '.join(problems)} is wrong")


def _userinfo(provider: OidcProvider, found: dict[str, Any], access_token: Any,
              subject: str) -> tuple[dict[str, Any], Exception | None]:
    """(what userinfo says of the person, why it did not say it): ({}, None) when the provider has none, or refuses."""
    if not isinstance(found.get("userinfo_endpoint"), str) or not isinstance(access_token, str):
        return {}, None
    try:
        info = _get(found["userinfo_endpoint"], "userinfo endpoint", provider=provider,
                    headers={"Authorization": f"Bearer {access_token}"})
    except Unavailable as error:
        return {}, error if error.status is None or error.status == 429 or error.status >= 500 else None
    return (info, None) if info.get("sub") == subject else ({}, Invalid("userinfo speaks of another subject"))


def _verified(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.lower() == "true")


def _address(value: Any) -> str | None:
    return accounts.normalize_email(value) if isinstance(value, str) else None


def _groups(value: Any) -> list[str] | None:
    if isinstance(value, str):
        return [whole(value)]
    if isinstance(value, list):
        return [whole(item) for item in value if isinstance(item, str)]
    return None


def complete(provider: OidcProvider, *, code: str, code_verifier: str, nonce: str, redirect_uri: str,
             client_secret: str | None) -> external.Identity:
    """The person the provider signed in, from the code it sent back (S2, S12). Groups nobody could be asked for are not
    "in none": they stay as they were, and where one is required nobody gets in (Entra ID names a place to ask at instead
    of more than 200 groups)."""
    found = metadata(provider)
    answer = _exchange(provider, found, code=code, code_verifier=code_verifier, redirect_uri=redirect_uri,
                       client_secret=client_secret)
    claims = _decode(provider, answer["id_token"], found)
    _check(claims, provider, nonce)
    wanted = ("email", "email_verified", provider.groups_claim)
    info, unsaid = _userinfo(provider, found, answer.get("access_token"), claims["sub"]) \
        if any(name not in claims for name in wanted) else ({}, None)
    merged = {**info, **claims}
    names = merged.get("_claim_names")
    if isinstance(names, dict) and provider.groups_claim in names:
        unsaid = unsaid or Invalid("the token has too many groups to name them")
    if provider.groups_claim in merged:
        unsaid = None
    elif unsaid is not None:
        if provider.required_groups:
            raise unsaid
        log.warning("provider %s: the groups of a person stay as they were: %s", provider.id, unsaid)
    email = merged.get("email") if isinstance(merged.get("email"), str) else None
    # the word of either on an address, but not of one on the other's: userinfo with another, verified address made the
    # token's verified (audit of 24. 12. 2026)
    verified = next((said["email_verified"] for said in (claims, info)
                     if "email_verified" in said and _address(said.get("email")) in (None, _address(email))), False)
    name = next((merged[key] for key in ("name", "preferred_username") if isinstance(merged.get(key), str)), None)
    return external.Identity(source="oidc", provider_id=provider.id,
                             external_id=external.oidc_external_id(provider, claims["sub"]), email=email,
                             email_verified=_verified(verified), name=name,
                             groups=_groups(merged.get(provider.groups_claim)), groups_unknown=unsaid is not None)


# --- the sign-in that waits for the provider (Ruling R2) -------------------------------------------------

@dataclasses.dataclass(frozen=True)
class _Login:
    browser: str  # what the cookie of the browser that started holds
    value: str
    until: float


_logins: dict[str, _Login] = {}  # by their state
_logins_lock = threading.Lock()


def _same_browser(held: _Login, cookie: str | None) -> bool:
    return secrets.compare_digest(held.browser.encode(), (cookie or "").encode("utf-8", "surrogatepass"))


def hold_login(state: str, cookie: str | None, value: str) -> str:
    """Keep what a sign-in needs when the provider sends the person back; what the browser's cookie is to hold until then: what
    it holds, where another sign-in of it waits here (a second tab), else something new. What somebody else put into the browser is
    never taken: their sign-in could end there (CodeQL's look at 1.3.1)."""
    moment = now()
    with _logins_lock:
        for expired in [key for key, held in _logins.items() if held.until <= moment]:
            del _logins[expired]
        browser = next((held.browser for held in _logins.values() if _same_browser(held, cookie)), "") if cookie else ""
        while len(_logins) >= LOGIN_MAX:
            del _logins[next(iter(_logins))]
        browser = browser or secrets.token_urlsafe(32)
        _logins[state] = _Login(browser, value, moment + LOGIN_LIFETIME)
        return browser


def take_login(state: str, browser: str | None) -> str | None:
    """What waits under the state, once and for the browser that started; None for an unknown, used or expired one, and
    for another browser, which takes nothing away from the right one."""
    with _logins_lock:
        held = _logins.get(state)
        if held is None or not _same_browser(held, browser):
            return None
        del _logins[state]
    return held.value if held.until > now() else None
