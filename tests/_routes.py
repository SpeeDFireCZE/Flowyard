# SPDX-License-Identifier: AGPL-3.0-or-later
"""The routes of an app and the guards each one runs, for tests/test_route_guards.py.

A route counts as signed-in only when require_user is among the dependencies it runs, at any
depth (so require_instance_admin counts too), or a base.require_principal(scope), which lets a
session or an API key with the scope in; a page write counts as CSRF-checked when require_csrf or
require_pre_session_csrf is. A key only reads (R11): a route that takes one is a GET under /api/
and does not also take require_user, which refuses every key. Routes are named "METHOD /path",
mounts "MOUNT /path".
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from starlette.routing import BaseRoute, Mount

from flowyard.web.base import PrincipalRequirement, require_csrf, require_pre_session_csrf, require_user

# Open without sign-in: the start page (it sends visitors to setup or sign-in itself), health
# for monitors, the first owner setup, sign-in, and sign-out (without a session it only clears
# the cookie).
# Webhooks (design of runs, B3): called by other systems, with no session and no CSRF token; a
# path answers only while its workflow's environment is on (tests/test_webhooks.py); the test address
# only once while somebody who may run the workflow listens (tests/test_webhook_tests.py, plan 18).
WEBHOOKS = frozenset(f"{method} {path}" for method in ("GET", "POST", "PUT", "PATCH", "DELETE")
                     for path in ("/webhook/{path:path}", "/webhook-uat/{path:path}", "/webhook-test/{path:path}"))
# Web forms (plan 29): filled in by people without an account; a send checks the form's own token (the forms before
# sign-in's, read from its body: tests/test_form_pages.py) and answers only while the form's environment is on.
FORMS = frozenset(f"{method} {path}" for method in ("GET", "POST")
                  for path in ("/form/{path:path}", "/form-uat/{path:path}", "/form-test/{path:path}"))
# A request of Approval (plan 35): its link answers anyone with it, or sends a person to sign in (a signed-in request);
# the answer checks the page's token from its body (tests/test_approval_pages.py).
APPROVALS = frozenset({"GET /approval/{token}", "POST /approval/{token}",
                       "GET /fill/{token}", "POST /fill/{token}"})  # a form a run waits for (plan 49)
# POST /setup/database: back to the choice of the database while no account exists (plan 27; its CSRF token, the
# first owner's addresses, and only a database chosen on the page: tests/test_login.py).
PUBLIC = frozenset({"GET /", "GET /healthz", "GET /setup", "POST /setup", "POST /setup/database", "GET /login",
                    "POST /login",
                    # a forgotten password and a link to set one (3. 12.): before sign-in, by their nature
                    "GET /password/forgot", "POST /password/forgot", "GET /password/set", "POST /password/set",
                    "POST /logout", "GET /auth/oidc/{provider_id}/start", "GET /auth/oidc/{provider_id}/callback"}) \
    | WEBHOOKS | FORMS | APPROVALS
PUBLIC_MOUNTS = frozenset({"/static"})
CSRF_GUARDS = frozenset({require_csrf, require_pre_session_csrf})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# What a route that takes a key may answer: a read (FastAPI's GET routes answer HEAD with 405).
KEY_METHODS = frozenset({"GET"})


def flat_routes(app: Any) -> list[BaseRoute]:
    """Every route of an app or router, those of included routers too: FastAPI keeps an included
    router as one entry without a path, whose routes are in .original_router.routes."""
    found: list[BaseRoute] = []
    for route in app.routes:
        included = getattr(route, "original_router", None)
        if included is None:
            found.append(route)
            continue
        context = route.include_context
        if context.prefix or context.dependencies:
            # The routes read here would miss them: a wrong path, a guard not seen.
            raise AssertionError("include_router(prefix=..., dependencies=...) is not read by tests/_routes.py: "
                                 "give the APIRouter itself the prefix or dependencies, or extend the helper")
        found.extend(flat_routes(included))
    return found


def dependency_calls(route: BaseRoute) -> set[Callable[..., Any]]:
    """The functions of every dependency the route runs, sub-dependencies included."""
    dependant = getattr(route, "dependant", None)
    pending = list(dependant.dependencies) if dependant is not None else []
    calls: set[Callable[..., Any]] = set()
    while pending:
        dependency = pending.pop()
        calls.add(dependency.call)
        pending.extend(dependency.dependencies)
    return calls


def _methods(route: BaseRoute) -> list[str]:
    return sorted(getattr(route, "methods", None) or {"ANY"})


def key_scopes(route: BaseRoute) -> set[str]:
    """The scopes of the base.require_principal() the route runs (empty: it takes no key)."""
    return {call.scope for call in dependency_calls(route) if isinstance(call, PrincipalRequirement)}


def unguarded(app: Any) -> list[str]:
    """Routes that answer without sign-in although PUBLIC does not list them."""
    found = []
    for route in flat_routes(app):
        if isinstance(route, Mount):
            if route.path not in PUBLIC_MOUNTS:
                found.append(f"MOUNT {route.path}")
        elif require_user not in dependency_calls(route) and not key_scopes(route):
            found.extend(name for name in (f"{method} {route.path}" for method in _methods(route))
                         if name not in PUBLIC)
    return sorted(found)


def _writes(app: Any, *, api: bool) -> Iterator[tuple[str, set[Callable[..., Any]]]]:
    """(name, dependency calls) of every write under /api/ (api=True) or outside it. Mounts are
    left out: a mount other than PUBLIC_MOUNTS already fails unguarded()."""
    for route in flat_routes(app):
        if isinstance(route, Mount) or route.path.startswith("/api/") != api:
            continue
        calls = dependency_calls(route)
        for method in _methods(route):
            if method not in SAFE_METHODS:
                yield f"{method} {route.path}", calls


def writes_without_csrf(app: Any) -> list[str]:
    """Page writes (any method but GET, HEAD and OPTIONS, outside /api/) that check no CSRF token."""
    return sorted(name for name, calls in _writes(app, api=False) if not calls & CSRF_GUARDS and name not in WEBHOOKS | FORMS | APPROVALS)


def page_writes(app: Any) -> list[str]:
    """Every page write (any method but GET, HEAD and OPTIONS, outside /api/), guarded or not."""
    return sorted(name for name, _calls in _writes(app, api=False))


def api_writes(app: Any) -> list[str]:
    """Every API write (any method but GET, HEAD and OPTIONS, under /api/), guarded or not."""
    return sorted(name for name, _calls in _writes(app, api=True))


def api_writes_without_user(app: Any) -> list[str]:
    """API writes that do not require a signed-in user."""
    return sorted(name for name, calls in _writes(app, api=True) if require_user not in calls)


def key_routes(app: Any) -> dict[str, str]:
    """{"METHOD /path": scope} of every route that takes an API key. More than one scope on one
    route shows as their sorted, comma-separated list."""
    found = {}
    for route in flat_routes(app):
        scopes = set() if isinstance(route, Mount) else key_scopes(route)
        if scopes:
            for method in _methods(route):
                found[f"{method} {route.path}"] = ",".join(sorted(scopes))
    return found


def key_routes_that_write(app: Any) -> list[str]:
    """Routes that take a key for anything but a read, or outside /api/ (R11: keys only read the API)."""
    found = []
    for route in flat_routes(app):
        if isinstance(route, Mount) or not key_scopes(route):
            continue
        found.extend(f"{method} {route.path}" for method in _methods(route)
                     if method not in KEY_METHODS or not route.path.startswith("/api/"))
    return sorted(found)


def key_routes_also_for_sessions_only(app: Any) -> list[str]:
    """Routes that take a key and require_user too: require_user refuses every key, so one of the
    two is a mistake."""
    return sorted(f"{method} {route.path}" for route in flat_routes(app)
                  if not isinstance(route, Mount) and key_scopes(route) and require_user in dependency_calls(route)
                  for method in _methods(route))
