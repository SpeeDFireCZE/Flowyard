# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fake OpenID Connect provider for the tests (design of sign-in through LDAP and OpenID Connect,
S9; plan 05, Task 4): its own RSA key, discovery, JWKS, an authorization step the test takes for the
person, a token endpoint that checks the client and PKCE, and userinfo. `handle` answers an
httpx.Request (httpx.MockTransport).

What a test may change: `claims` (more claims of the ID token), `userinfo` (what userinfo says; a number: it fails so),
`token_changes` (claims to change; with "_forged" the token is signed by `forger`, a key of the same
kid), `down` (no answer at all), `rotate()` (a new key, the old one gone from JWKS), `registered` (the redirect
addresses its page of sign-in accepts)."""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey

ISSUER = "https://idp.example.test/realms/staff"
CLIENT_ID = "flowyard"
CLIENT_SECRET = "client-secret-1"


class FakeIdP:
    def __init__(self, issuer: str = ISSUER) -> None:
        self.issuer = issuer
        self.key = RSAKey.generate_key(2048, parameters={"kid": "key-1", "use": "sig", "alg": "RS256"})
        self.forger = RSAKey.generate_key(2048, parameters={"kid": "key-1", "use": "sig", "alg": "RS256"})
        self.claims: dict[str, Any] = {}
        self.userinfo: dict[str, Any] | int | None = None
        self.token_changes: dict[str, Any] = {}
        self.down = False
        self.requests: list[str] = []  # "METHOD path" of every request
        self.codes: dict[str, dict[str, Any]] = {}
        self.token_bodies: list[dict[str, list[str]]] = []
        self.registered: set[str] | None = None  # the redirect addresses it accepts; None: any (plan 68)

    # --- what the test does ------------------------------------------------------------------------

    def rotate(self) -> None:
        """A new signing key; JWKS shows only it."""
        self.key = RSAKey.generate_key(2048, parameters={"kid": f"key-{secrets.token_hex(3)}", "use": "sig",
                                                         "alg": "RS256"})

    def authorize(self, url: str, *, subject: str = "s-1", email: str | None = "nora@example.com",
                  email_verified: bool | None = True, name: str | None = "Nora", groups: list[str] | None = None) -> str:
        """The person signs in at the provider: the code the provider would send back, for the
        authorization URL Flowyard sent the browser to."""
        params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        assert params["response_type"] == "code" and params["client_id"] == CLIENT_ID
        code = secrets.token_urlsafe(16)
        claims = {"sub": subject, "name": name, "email": email, "email_verified": email_verified, "groups": groups}
        self.codes[code] = {"params": params, "claims": {key: value for key, value in claims.items() if value is not None}}
        return code

    # --- the provider ------------------------------------------------------------------------------

    def metadata(self) -> dict[str, Any]:
        return {"issuer": self.issuer, "authorization_endpoint": f"{self.issuer}/authorize",
                "token_endpoint": f"{self.issuer}/token", "jwks_uri": f"{self.issuer}/jwks",
                "userinfo_endpoint": f"{self.issuer}/userinfo", "response_types_supported": ["code"],
                "code_challenge_methods_supported": ["S256"], "id_token_signing_alg_values_supported": ["RS256"],
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"]}

    def _token(self, body: dict[str, list[str]], authorization: str | None) -> httpx.Response:
        self.token_bodies.append(body)
        values = {key: value[0] for key, value in body.items()}
        client_id, secret = values.get("client_id"), values.get("client_secret")
        if authorization and authorization.startswith("Basic "):  # form-urlencoded parts (RFC 6749 2.3.1)
            client_id, secret = (unquote_plus(part) for part in base64.b64decode(authorization[6:]).decode().split(":", 1))
        if client_id != CLIENT_ID or secret != globals()["CLIENT_SECRET"]:
            return httpx.Response(401, json={"error": "invalid_client"})
        held = self.codes.pop(values.get("code", ""), None)
        if held is None or values.get("grant_type") != "authorization_code" \
                or values.get("redirect_uri") != held["params"]["redirect_uri"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        challenge = base64.urlsafe_b64encode(hashlib.sha256(values.get("code_verifier", "").encode()).digest())
        if held["params"].get("code_challenge_method") != "S256" \
                or challenge.rstrip(b"=").decode() != held["params"].get("code_challenge"):
            return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": CLIENT_ID, "iat": now, "exp": now + 300,
                  "nonce": held["params"].get("nonce"), **held["claims"], **self.claims}
        key = self.key
        if self.token_changes:
            claims.update(self.token_changes)
            key = self.forger if self.token_changes.pop("_forged", False) else key
        claims = {name: value for name, value in claims.items() if value is not None}
        token = jwt.encode({"alg": "RS256", "kid": key.kid}, claims, key)
        self.last_claims = claims
        return httpx.Response(200, json={"access_token": f"at-{held['claims']['sub']}", "token_type": "Bearer",
                                         "id_token": token, "expires_in": 300})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        if self.down:
            raise httpx.ConnectError("the provider is down", request=request)
        base = urlsplit(self.issuer).path
        path = request.url.path[len(base):] if request.url.path.startswith(base) else request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.metadata())
        if path == "/jwks":
            return httpx.Response(200, json=KeySet([self.key]).as_dict(private=False))
        if path == "/token" and request.method == "POST":
            return self._token(parse_qs(request.content.decode()), request.headers.get("authorization"))
        if path == "/authorize" and request.method == "GET":  # its page of sign-in (the test of a connection)
            redirect_uri = query(str(request.url)).get("redirect_uri", "")
            if self.registered is not None and redirect_uri not in self.registered:
                return httpx.Response(400, text="Invalid parameter: redirect_uri")
            return httpx.Response(200, text="<html><body>Sign in</body></html>")
        if path == "/userinfo":
            if self.userinfo is None or isinstance(self.userinfo, int):
                return httpx.Response(self.userinfo or 404)
            return httpx.Response(200, json=self.userinfo)
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


def redirect_location(response: Any) -> str:
    assert response.status_code in (302, 303), response.status_code
    return response.headers["location"]


def query(url: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


__all__ = ["CLIENT_ID", "CLIENT_SECRET", "ISSUER", "FakeIdP", "query", "redirect_location"]
