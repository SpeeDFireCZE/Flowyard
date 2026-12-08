# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 68 (the owner, 8. 12.): a test of the connection to an OpenID Connect provider, check by check, against the
fake provider of tests/fake_idp.py: the discovery, the issuer, the keys, the client and its secret, the redirect
address. Every message is free of the client secret."""
from __future__ import annotations

import httpx
import pytest

from flowyard.auth import oidc, oidc_check
from flowyard.models import OidcProvider
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeIdP

CALLBACK = "https://flowyard.example.com/auth/oidc/1/callback"
INTERNAL = "http://keycloak.auth.svc:8080"


@pytest.fixture
def idp(monkeypatch):
    fake = FakeIdP()
    monkeypatch.setattr(oidc, "TRANSPORT", fake.transport())
    oidc.forget_cache()
    yield fake
    oidc.forget_cache()


def provider(**changes):
    return OidcProvider(**{"name": "Staff SSO", "issuer": ISSUER, "client_id": CLIENT_ID, "scopes": "openid email",
                           **changes})


def results(checks):
    return [(one.key, one.ok) for one in checks]


def said(checks):
    return " ".join(one.message.format(**one.values) for one in checks)


def test_a_provider_that_works_passes_every_check(idp):
    checks = oidc_check.check_connection(provider(), CLIENT_SECRET, CALLBACK)
    assert results(checks) == [("discovery", True), ("issuer", True), ("keys", True), ("client", True),
                               ("redirect", True)]
    assert oidc_check.passed(checks)


def test_without_a_redirect_address_its_check_is_not_made(idp):
    assert [one.key for one in oidc_check.check_connection(provider(), CLIENT_SECRET, None)] == [
        "discovery", "issuer", "keys", "client"]


def test_a_wrong_secret_fails_the_client_check(idp):
    checks = oidc_check.check_connection(provider(), "not-the-secret", None)
    assert results(checks)[-1] == ("client", False) and not oidc_check.passed(checks)


def test_an_issuer_the_provider_does_not_name(idp, monkeypatch):
    """Keycloak without its hostname names the address it was asked at."""
    real = idp.metadata
    monkeypatch.setattr(idp, "metadata", lambda: {**real(), "issuer": "https://sso.inside.test/realms/staff"})
    checks = oidc_check.check_connection(provider(), CLIENT_SECRET, None)
    issuer = next(one for one in checks if one.key == "issuer")
    assert issuer.ok is False and issuer.values["found"] == "https://sso.inside.test/realms/staff"
    assert not oidc_check.passed(checks)


def test_a_redirect_address_the_provider_does_not_know(idp):
    idp.registered = {"https://other.example.com/cb"}
    checks = oidc_check.check_connection(provider(), CLIENT_SECRET, CALLBACK)
    assert results(checks)[-1] == ("redirect", False)
    assert oidc_check.passed(checks)  # it is not one of the four that save (it can pass only once saved)


def test_a_provider_that_does_not_answer(idp):
    idp.down = True
    checks = oidc_check.check_connection(provider(), CLIENT_SECRET, CALLBACK)
    assert results(checks) == [("discovery", False)] and "ConnectError" in said(checks)


@pytest.mark.parametrize("echo", [f"bad request: client_secret={CLIENT_SECRET}",
                                  "x" * 190 + CLIENT_SECRET])  # where the message is cut: not even a piece of it
def test_the_secret_never_shows(idp, monkeypatch, echo):  # Review Focus 3
    real = idp.handle

    def echoing(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(500, text=echo)
        return real(request)

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(echoing))
    checks = oidc_check.check_connection(provider(), CLIENT_SECRET, None)
    assert results(checks)[-1] == ("client", False)
    assert CLIENT_SECRET[:8] not in said(checks) and "••••" in said(checks)


def test_through_the_internal_address(idp, monkeypatch):
    seen = []

    def handle(request):
        seen.append(f"{request.url.scheme}://{request.url.netloc.decode()}")
        return idp.handle(request)

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(handle))
    checks = oidc_check.check_connection(provider(internal_url=INTERNAL), CLIENT_SECRET, CALLBACK)
    assert oidc_check.passed(checks) and seen and set(seen) == {INTERNAL}



def test_the_secret_never_shows_encoded(idp, monkeypatch):
    """Review of plans 63 and 68, Minor 3: an answer that echoes the form-encoded body showed the secret encoded."""
    secret = "a+b/c=d&e"
    real_metadata, real_handle = idp.metadata, idp.handle
    monkeypatch.setattr(idp, "metadata", lambda: {**real_metadata(), "token_endpoint_auth_methods_supported": ["client_secret_post"]})

    def echoing(request):
        if request.url.path.endswith("/token"):
            return httpx.Response(500, text=request.content.decode())
        return real_handle(request)

    monkeypatch.setattr(oidc, "TRANSPORT", httpx.MockTransport(echoing))
    checks = oidc_check.check_connection(provider(), secret, None)
    from urllib.parse import quote, quote_plus

    text = said(checks)
    assert secret not in text and quote_plus(secret) not in text and quote(secret, safe="") not in text
