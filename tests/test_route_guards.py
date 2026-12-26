# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route guards: a route needs a signed-in user unless tests/_routes.py lists it as public, every
page write checks its CSRF token and every API write needs a user. An API key reads only the GET
routes that ask for it with require_principal(scope) - exactly the map below - and never writes
(R11). A new route that forgets its guard, or lets a key in by mistake, fails here instead of
opening a hole that no other test sees."""
import pytest
from fastapi import APIRouter, Depends, FastAPI

from flowyard.web.base import ANY_SCOPE, require_principal, require_user
from tests._routes import (api_writes, api_writes_without_user, flat_routes, key_routes,
                           key_routes_also_for_sessions_only, key_routes_that_write, page_writes, unguarded,
                           writes_without_csrf)

# Every route an API key may read, with the scope it needs (design of users and API keys, section 6);
# "any": every valid key, whatever its scopes (the description of the API, R10). Everything else
# under /api/ is for a signed-in session only: /api/v1/me, the members of projects and groups, and
# the keys themselves.
KEY_ROUTES = {
    "GET /api/v1/projects": "projects:read",
    "GET /api/v1/projects/{project_id}": "projects:read",
    "GET /api/v1/workflows": "workflows:read",
    "GET /api/v1/workflows/{workflow_id}": "workflows:read",
    "GET /api/v1/workflows/{workflow_id}/definition": "workflows:read",
    "GET /api/v1/workflows/{workflow_id}/failure-workflows": "workflows:read",  # plan 17
    "GET /api/v1/workflows/{workflow_id}/callable-workflows": "workflows:read",  # plan 20
    "GET /api/v1/credentials": "credentials:read",  # plan 21: names, never values
    "GET /api/v1/credentials/{credential_id}": "credentials:read",
    "GET /api/v1/workflows/{workflow_id}/test-webhook": "workflows:read",  # plan 18
    "GET /api/v1/workflows/{workflow_id}/versions": "workflows:read",  # plan 30
    "GET /api/v1/workflows/{workflow_id}/versions/{number}": "workflows:read",
    "GET /api/v1/workflows/{workflow_id}/runs": "executions:read",
    "GET /api/v1/runs/{run_id}": "executions:read",
    "GET /api/v1/runs/{run_id}/steps/{node_id}": "executions:read",
    "GET /api/v1/runs/{run_id}/files/{file_id}": "executions:read",
    "GET /api/v1/tags": "workflows:read",
    "GET /api/v1/insights": "insights:read",
    "GET /api/v1/users": "users:read",
    "GET /api/v1/groups": "users:read",
    "GET /api/v1/groups/{group_id}": "users:read",
    "GET /api/v1/openapi.json": "any",
}

pytestmark = pytest.mark.guard


@pytest.fixture
def app(settings):
    from flowyard.web import create_app

    app = create_app(settings)
    yield app
    app.state.database.dispose()


def test_only_listed_routes_are_open_without_sign_in(app):
    assert unguarded(app) == []


def test_every_page_write_checks_csrf(app):
    # A route open without sign-in passes here with require_csrf too, although without a session
    # it checks nothing: on purpose. A request without a session carries no power to forge
    # (POST /logout then only ends the cookie's session). A public form that must refuse forged
    # posts before sign-in, such as /login and /setup, takes require_pre_session_csrf instead.
    assert writes_without_csrf(app) == []


def test_api_writes_require_sign_in(app):
    assert api_writes_without_user(app) == []


def test_route_list_reaches_included_routers(app):
    paths = {route.path for route in flat_routes(app)}
    # /project-colors.css: the colours of the projects one sees, for a signed-in user only (it is
    # no static file and not in PUBLIC, so test_only_listed_routes_are_open_without_sign_in holds it).
    assert {"/healthz", "/settings", "/project-colors.css", "/api/v1/me", "/settings/interface", "/account/theme",
            "/api/v1/me/theme", "/api/v1/projects", "/api/v1/projects/{project_id}", "/api/v1/workflows",
            "/api/v1/workflows/{workflow_id}", "/api/v1/workflows/{workflow_id}/duplicate",
            "/api/v1/workflows/{workflow_id}/move", "/api/v1/tags", "/api/v1/users", "/api/v1/users/{user_id}",
            "/api/v1/groups", "/api/v1/groups/{group_id}", "/api/v1/groups/{group_id}/members",
            "/api/v1/groups/{group_id}/members/{user_id}", "/api/v1/projects/{project_id}/members",
            "/api/v1/projects/{project_id}/members/{member_id}"} <= paths


def test_every_api_write_of_projects_and_workflows_is_seen_by_the_guard(app):
    """The API writes the guard checks include every new write, so a forgotten require_user there
    would show in test_api_writes_require_sign_in."""
    assert {"POST /api/v1/projects", "PATCH /api/v1/projects/{project_id}", "DELETE /api/v1/projects/{project_id}",
            "POST /api/v1/workflows", "PATCH /api/v1/workflows/{workflow_id}",
            "DELETE /api/v1/workflows/{workflow_id}", "POST /api/v1/workflows/{workflow_id}/duplicate",
            "POST /api/v1/workflows/{workflow_id}/move"} <= set(api_writes(app))


def test_every_api_write_of_users_groups_and_members_is_seen_by_the_guard(app):
    """Accounts, groups and the members of projects change only through a signed-in session (R11):
    the guard of test_api_writes_require_sign_in reads every one of their writes."""
    assert {"POST /api/v1/users", "PATCH /api/v1/users/{user_id}", "DELETE /api/v1/users/{user_id}",
            "POST /api/v1/groups", "PATCH /api/v1/groups/{group_id}", "DELETE /api/v1/groups/{group_id}",
            "POST /api/v1/groups/{group_id}/members", "DELETE /api/v1/groups/{group_id}/members/{user_id}",
            "POST /api/v1/projects/{project_id}/members", "PATCH /api/v1/projects/{project_id}/members/{member_id}",
            "DELETE /api/v1/projects/{project_id}/members/{member_id}"} <= set(api_writes(app))


def test_keys_read_exactly_these_routes(app):
    assert key_routes(app) == KEY_ROUTES


def test_no_route_lets_a_key_write(app):
    assert key_routes_that_write(app) == []
    assert key_routes_also_for_sessions_only(app) == []


def test_the_api_of_the_keys_is_for_a_session_only(app):
    """Keys never manage keys (R11): every route of them requires a signed-in session."""
    routes = {route.path for route in flat_routes(app)}
    assert {"/api/v1/me/api-keys", "/api/v1/me/api-keys/{key_id}", "/api/v1/api-keys",
            "/api/v1/api-keys/{key_id}"} <= routes
    assert {"POST /api/v1/me/api-keys", "DELETE /api/v1/me/api-keys/{key_id}", "POST /api/v1/api-keys",
            "PATCH /api/v1/api-keys/{key_id}", "DELETE /api/v1/api-keys/{key_id}"} <= set(api_writes(app))
    assert not {name for name in key_routes(app) if "api-keys" in name}


def test_every_page_write_of_projects_and_workflows_is_seen_by_the_guard(app):
    """The page forms of the overview, the projects and the workflows are among the writes whose CSRF
    check test_every_page_write_checks_csrf reads."""
    assert {"POST /projects", "POST /projects/{project_id}", "POST /projects/{project_id}/delete", "POST /workflows",
            "POST /workflows/{workflow_id}", "POST /workflows/{workflow_id}/duplicate",
            "POST /workflows/{workflow_id}/move", "POST /workflows/{workflow_id}/delete"} <= set(page_writes(app))


def _bare_app(router: APIRouter) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.include_router(router)
    return app


def test_guards_catch_what_they_should():
    router = APIRouter()

    @router.post("/open")
    def open_write() -> dict:
        return {}

    @router.get("/secret")
    def secret() -> dict:
        return {}

    app = _bare_app(router)
    assert unguarded(app) == ["GET /secret", "POST /open"]
    assert writes_without_csrf(app) == ["POST /open"]
    # FastAPI's own API documentation is a route like any other.
    assert "GET /openapi.json" in unguarded(FastAPI())


def test_api_guard_catches_an_api_write_without_user():
    router = APIRouter()

    @router.put("/api/v1/thing")
    def put_thing() -> dict:
        return {}

    app = _bare_app(router)
    assert api_writes_without_user(app) == ["PUT /api/v1/thing"]
    assert writes_without_csrf(app) == []  # an API write has the X-Flowyard header rule instead


def test_include_with_prefix_is_refused_not_misread():
    router = APIRouter()

    @router.get("/login")
    def looks_public() -> dict:
        return {}

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.include_router(router, prefix="/admin")
    with pytest.raises(AssertionError, match="prefix"):
        unguarded(app)


def test_key_guards_catch_a_key_that_may_write():
    """The check of the check: a write that takes a key, a page that takes one and a route that takes
    a key and require_user are all caught; a GET that takes a key counts as guarded."""
    router = APIRouter()

    @router.post("/api/v1/thing")
    def post_thing(_viewer=Depends(require_principal("workflows:read"))) -> dict:
        return {}

    @router.get("/api/v1/thing")
    def get_thing(_viewer=Depends(require_principal("workflows:read"))) -> dict:
        return {}

    @router.get("/page")
    def page(_viewer=Depends(require_principal("projects:read"))) -> dict:
        return {}

    @router.get("/api/v1/both")
    def both(_viewer=Depends(require_principal("users:read")), _user=Depends(require_user)) -> dict:
        return {}

    @router.delete("/api/v1/any")
    def delete_any(_viewer=Depends(require_principal(ANY_SCOPE))) -> dict:
        return {}

    app = _bare_app(router)
    assert key_routes_that_write(app) == ["DELETE /api/v1/any", "GET /page", "POST /api/v1/thing"]
    assert api_writes_without_user(app) == ["DELETE /api/v1/any", "POST /api/v1/thing"]
    assert key_routes_also_for_sessions_only(app) == ["GET /api/v1/both"]
    assert key_routes(app) == {"POST /api/v1/thing": "workflows:read", "GET /api/v1/thing": "workflows:read",
                               "GET /page": "projects:read", "GET /api/v1/both": "users:read",
                               "DELETE /api/v1/any": "any"}
    assert unguarded(app) == []


def test_a_scope_that_does_not_exist_is_refused():
    with pytest.raises(ValueError, match="workflows:write"):
        require_principal("workflows:write")
    with pytest.raises(ValueError):
        require_principal("*")  # a route names what it reads; "everything" is a key's, not a route's
