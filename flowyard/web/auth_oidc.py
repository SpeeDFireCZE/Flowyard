# SPDX-License-Identifier: AGPL-3.0-or-later
"""The way to an OpenID Connect provider and back (design of sign-in through LDAP and OpenID
Connect, S2, S3, S12, S16; plan 05, Task 4).

GET /auth/oidc/{id}/start sends the browser to the provider with a fresh state, nonce and PKCE
verifier; those and the page to go back to wait in the memory of the process (oidc.hold_login), the
browser keeps only the handle, in the HttpOnly cookie flowyard_oidc (SameSite=Lax: the provider sends
the browser back with a top-level GET). GET /auth/oidc/{id}/callback takes them once, compares the
state, lets oidc.complete check the code and the token, and signs the person in through
flowyard.auth.external. Anything that goes wrong shows the sign-in page with one general sentence
(S5.3, S17); the detail goes to the log. The callback address is FLOWYARD_PUBLIC_URL's: without it
no provider can be turned on (the settings refuse it) and these routes say so in the log.
"""
from __future__ import annotations

import json
import logging
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from ..auth import external, oidc
from ..auth import settings as sign_in_settings
from ..notifications import events as notification_events
from ..i18n_keys import N_
from ..login_throttle import ClientLimit
from ..models import OidcProvider
from ..text_keys import has_control_characters
from .base import client_ip, cookie_secure, get_db, safe_next
from .login import TOO_MANY_ATTEMPTS, login_form, start_session

COOKIE = "flowyard_oidc"
COOKIE_PATH = "/auth/oidc/"
NOT_SIGNED_IN = N_("Signing in through the provider did not work. Try again, or ask an admin.")

router = APIRouter()
log = logging.getLogger("flowyard.web.auth_oidc")


def _provider(db: Session, provider_id: int) -> OidcProvider | None:
    provider = db.get(OidcProvider, provider_id)
    return provider if provider is not None and provider.enabled else None


def _callback(request: Request, provider_id: int) -> str | None:
    origin = request.app.state.settings.public_origin
    return f"{origin}/auth/oidc/{provider_id}/callback" if origin else None


def _failed(request: Request, detail: str, *args: object, next_path: str = "/") -> Response:
    """The sign-in page with the general sentence, still leading back to `next_path`; the cookie goes."""
    log.warning("sign-in through a provider failed: " + detail, *args)
    response = login_form(request, "", safe_next(next_path), NOT_SIGNED_IN, 401)
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response


def provider_down(error: Exception) -> bool:
    """Whether a failure says sign-in through the provider is down (Settings → Notifications, plan 31): no answer, an
    error of its own (5xx), or a refusal no visitor caused (the discovery, the keys; invalid_client). A code the token
    endpoint refuses (400) is anybody's to send (review M9), and an answer not to be trusted is no outage."""
    if not isinstance(error, oidc.Unavailable):
        return False
    return error.status is None or not (error.status == 400 and error.source == "token endpoint")


# Starts of one client in ten minutes (audit of 5. 12., I2): each start holds a waiting sign-in, the oldest of 10 000
# is pushed out, so one client asking fast ended everybody's sign-in. Far above what an office behind one address
# needs (every sign-in is one start), far below the 10 000 even for a whole IPv6 /48 (four times this).
START_LIMIT = 300
START_WINDOW = 600.0


def starts_limiter() -> ClientLimit:
    """The count of one instance (app.state.oidc_starts), as its brake of sign-in."""
    return ClientLimit(limit=START_LIMIT, window_seconds=START_WINDOW)


@router.get("/auth/oidc/{provider_id}/start")
def start(request: Request, provider_id: int, next: str = "/", login_hint: str = "",  # noqa: A002
          db: Session = Depends(get_db)) -> Response:
    if not request.app.state.oidc_starts.allow(client_ip(request)):
        return login_form(request, "", safe_next(next), TOO_MANY_ATTEMPTS, 429)
    provider = _provider(db, provider_id)
    if provider is None:  # no button leads here
        raise HTTPException(status_code=404)
    redirect_uri = _callback(request, provider_id)
    if redirect_uri is None:
        return _failed(request, "FLOWYARD_PUBLIC_URL is not set, so provider %s has no callback address", provider_id,
                       next_path=next)
    state, nonce, verifier = oidc.new_secrets()
    try:
        hint = login_hint.strip()[:320]
        target = oidc.authorization_url(provider, state=state, nonce=nonce, code_verifier=verifier,
                                        redirect_uri=redirect_uri,
                                        login_hint=None if not hint or has_control_characters(hint) else hint)
    except (oidc.Unavailable, oidc.Invalid) as error:
        if provider_down(error):
            notification_events.sign_in_said(provider.name, f"oidc:{provider_id}", str(error)[:300])
        return _failed(request, "provider %s: %s", provider_id, error, next_path=next)
    handle = oidc.hold_login(json.dumps({"provider": provider_id, "state": state, "nonce": nonce,
                                         "verifier": verifier, "next": safe_next(next)}))
    response = RedirectResponse(target, status_code=302)
    response.set_cookie(COOKIE, handle, max_age=int(oidc.LOGIN_LIFETIME), path=COOKIE_PATH, httponly=True,
                        secure=cookie_secure(request), samesite="lax")
    return response


@router.get("/auth/oidc/{provider_id}/callback")
def callback(request: Request, provider_id: int, code: str = "", state: str = "", error: str = "",
             db: Session = Depends(get_db)) -> Response:
    held = oidc.take_login(request.cookies.get(COOKIE))
    if held is None:
        return _failed(request, "provider %s: no sign-in waits for this browser (none, used or expired)", provider_id)
    waiting = json.loads(held)
    if waiting["provider"] != provider_id or not secrets.compare_digest(waiting["state"].encode(), state.encode()):
        return _failed(request, "provider %s: the state does not match", provider_id)
    back = waiting["next"]
    if error or not code:
        return _failed(request, "provider %s answered %r", provider_id, error[:200] or "no code", next_path=back)
    provider = _provider(db, provider_id)
    redirect_uri = _callback(request, provider_id)
    if provider is None or redirect_uri is None:
        return _failed(request, "provider %s is gone, turned off or has no callback address", provider_id,
                       next_path=back)
    secret = sign_in_settings.provider_secret(provider, request.app.state.secret_box)
    try:
        identity = oidc.complete(provider, code=code, code_verifier=waiting["verifier"], nonce=waiting["nonce"],
                                 redirect_uri=redirect_uri, client_secret=secret)
    except (oidc.Unavailable, oidc.Invalid) as problem:
        if provider_down(problem):  # the provider's own words, never the client secret (review M9)
            said = str(problem).replace(secret, "••••") if secret else str(problem)
            notification_events.sign_in_said(provider.name, f"oidc:{provider_id}", said[:300])
        return _failed(request, "provider %s: %s", provider_id, problem, next_path=back)
    notification_events.sign_in_said(provider.name, f"oidc:{provider_id}", None)
    try:
        user = external.sign_in(db, identity, external.rules_for_provider(provider), ip=client_ip(request))
    except external.Refused as refused:
        db.commit()  # the refusal's audit event
        return _failed(request, "provider %s: refused (%s)", provider_id, refused.reason, next_path=back)
    response = start_session(request, db, user, waiting["next"])
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response
