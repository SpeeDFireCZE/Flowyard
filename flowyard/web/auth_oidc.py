# SPDX-License-Identifier: AGPL-3.0-or-later
"""The way to an OpenID Connect provider and back (design of sign-in through LDAP and OpenID
Connect, S2, S3, S12, S16; plan 05, Task 4).

GET /auth/oidc/{id}/start sends the browser to the provider with a fresh state, nonce and PKCE
verifier; those and the page to go back to wait in the memory of the process under the state
(oidc.hold_login), and only the browser that started may take them: it keeps a secret of its own for
all the sign-ins it has under way (two tabs), in the HttpOnly cookie flowyard_oidc (SameSite=Lax: the
provider sends the browser back with a top-level GET). GET /auth/oidc/{id}/callback takes them once,
lets oidc.complete check the code and the token, and signs the person in through
flowyard.auth.external. No session of the database waits for the provider. Anything that goes wrong shows the sign-in page
with one general sentence (S5.3, S17); the detail goes to the log. The callback address is FLOWYARD_PUBLIC_URL's: without
it no provider can be turned on (the settings refuse it) and these routes say so in the log.
"""
from __future__ import annotations

import json
import logging
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from ..auth import external, oidc
from ..auth import settings as sign_in_settings
from ..notifications import events as notification_events
from ..i18n_keys import N_
from ..login_throttle import ClientLimit
from ..models import OidcProvider
from ..projects import by_id
from ..text_keys import has_control_characters
from .base import DB, client_ip, cookie_name, cookie_secure, safe_next
from .login import TOO_MANY_ATTEMPTS, login_form, start_session

# As the session's: over https "__Host-…", which no other site of the domain can set. One could plant the cookie of a
# sign-in of its own, and the victim led to the callback was signed in as the attacker (audit of 24. 12. 2026).
COOKIE = "flowyard_oidc"
NOT_SIGNED_IN = N_("Signing in through the provider did not work. Try again, or ask an admin.")

router = APIRouter()
log = logging.getLogger("flowyard.web.auth_oidc")


def _provider(db: Session, provider_id: int) -> OidcProvider | None:
    """The provider, if it is turned on, no longer the session's: that is committed while the provider is asked, and what
    is read of it after that is read anew."""
    provider = by_id(db, OidcProvider, provider_id)
    if provider is None or not provider.enabled:
        return None
    db.expunge(provider)
    db.commit()
    return provider


def _failed(request: Request, db: Session, detail: str, *args: object, next_path: str = "/") -> Response:
    """The sign-in page with the general sentence, still leading back to `next_path`."""
    if (more := request.app.state.sparing.more(detail)) is not None:
        log.warning("sign-in through a provider failed: " + detail + "%s", *args, more)
    return login_form(request, db, "", safe_next(next_path), NOT_SIGNED_IN, 401)


def _say(provider: OidcProvider, error: Exception | None) -> None:
    """Tell that signing in through the provider is down, or works (Settings → Notifications)."""
    if error is None or provider_down(error):
        notification_events.sign_in_said(provider.name, f"oidc:{provider.id}", str(error)[:300] if error else None)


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
          db: Session = DB) -> Response:
    if not request.app.state.oidc_starts.allow(client_ip(request)):
        return login_form(request, db, "", safe_next(next), TOO_MANY_ATTEMPTS, 429)
    provider = _provider(db, provider_id)
    if provider is None:  # no button leads here
        raise HTTPException(status_code=404)
    redirect_uri = sign_in_settings.callback_address(request.app.state.settings.public_origin, provider_id)
    if redirect_uri is None:
        return _failed(request, db, "FLOWYARD_PUBLIC_URL is not set, so provider %s has no callback address",
                       provider_id, next_path=next)
    state, nonce, verifier = oidc.new_secrets()
    hint = login_hint.strip()[:320]
    try:
        target = oidc.authorization_url(provider, state=state, nonce=nonce, code_verifier=verifier,
                                        redirect_uri=redirect_uri,
                                        login_hint=None if not hint or has_control_characters(hint) else hint)
    except (oidc.Unavailable, oidc.Invalid) as error:
        _say(provider, error)
        return _failed(request, db, "provider %s: %s", provider_id, error, next_path=next)
    name = cookie_name(request, COOKIE)
    browser = request.cookies.get(name) or secrets.token_urlsafe(32)
    oidc.hold_login(state, browser, json.dumps({"provider": provider_id, "nonce": nonce, "verifier": verifier,
                                                "next": safe_next(next)}))
    response = RedirectResponse(target, status_code=302)
    response.set_cookie(name, browser, max_age=int(oidc.LOGIN_LIFETIME), path="/", httponly=True,
                        secure=cookie_secure(request), samesite="lax")
    return response


@router.get("/auth/oidc/{provider_id}/callback")
def callback(request: Request, provider_id: int, code: str = "", state: str = "", error: str = "",
             db: Session = DB) -> Response:
    held = oidc.take_login(state, request.cookies.get(cookie_name(request, COOKIE)))
    waiting = json.loads(held) if held is not None else None
    if waiting is None or waiting["provider"] != provider_id:
        return _failed(request, db, "provider %s: no sign-in of this browser waits for it (none, used or expired)",
                       provider_id)
    back = waiting["next"]
    if error or not code:
        return _failed(request, db, "provider %s answered %r", provider_id, error[:200] or "no code", next_path=back)
    provider = _provider(db, provider_id)
    redirect_uri = sign_in_settings.callback_address(request.app.state.settings.public_origin, provider_id)
    if provider is None or redirect_uri is None:
        return _failed(request, db, "provider %s is gone, turned off or has no callback address", provider_id,
                       next_path=back)
    secret = sign_in_settings.provider_secret(provider, request.app.state.secret_box)
    try:
        identity = oidc.complete(provider, code=code, code_verifier=waiting["verifier"], nonce=waiting["nonce"],
                                 redirect_uri=redirect_uri, client_secret=secret)
    except (oidc.Unavailable, oidc.Invalid) as problem:
        _say(provider, problem)
        return _failed(request, db, "provider %s: %s", provider_id, problem, next_path=back)
    _say(provider, None)
    try:
        user = external.sign_in(db, identity, ip=client_ip(request))
    except external.Refused as refused:
        db.commit()  # the refusal's audit event
        return _failed(request, db, "provider %s: refused (%s)", provider_id, refused.reason, next_path=back)
    return start_session(request, db, user, back)
