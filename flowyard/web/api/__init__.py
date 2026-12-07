# SPDX-License-Identifier: AGPL-3.0-or-later
"""The JSON API under /api/v1: projects, workflows and tags (design: workflows and projects,
section 6), the members of projects, the directory of users, the groups and the API keys (design:
users and API keys, section 6). The engine (stage 2) and the editor (stage 3) build on it.

The same rules as /api/v1/me: a signed-in user, the X-Flowyard header and a JSON body for every
write (GuardMiddleware). Some reads take an API key instead (web.base.require_principal with a
scope; the map is in tests/test_route_guards.py); keys never write (R11). The routes only call the
domain (flowyard.projects, flowyard.workflows, flowyard.project_members, flowyard.users_admin,
flowyard.groups, flowyard.api_keys), which decides who sees what and what their role allows
(flowyard.roles); its errors become answers in web.base: NotFound is 404 {"error": "not_found"}
(also for what somebody may not see), Forbidden is 403 {"error": "forbidden", "message"}
(something somebody sees but may not do: the message says why, in the reader's language), Invalid is 422 {"error": "invalid", "problems": [{"field", "message"}]} with
each message in the reader's language. A body is a pydantic model that refuses unknown keys and
values of another type (422 {"error": "invalid"}).

What this package shares: the base of the bodies, the shape of a list and of a time. And the
description of the API (R10): GET /api/v1/openapi.json, for a signed-in session and for any valid key
(whatever its scopes), never for nobody. It is FastAPI's description of the app with only the paths
under /api/ and the schemas they use; /docs, /redoc and /openapi.json stay off (create_app), and
there is no Swagger UI: it would need scripts from elsewhere, which the CSP refuses."""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from ...principals import Viewer
from ..base import ANY_SCOPE, require_principal

router = APIRouter(prefix="/api/v1")
SCHEMA_REF = "#/components/schemas/"


class Body(BaseModel):
    """A request body: an unknown key, or a value of another type ("1" for 1), is refused."""

    model_config = ConfigDict(extra="forbid", strict=True)


def listing(items: Sequence[Any], *, total: int | None = None, page: int = 1, pages: int = 1) -> dict[str, Any]:
    """Every list of the API has one shape; the lists that are not paged are one page."""
    return {"items": list(items), "total": len(items) if total is None else total, "page": page, "pages": pages}


def timestamp(value: datetime) -> str:
    """A time as ISO 8601 in UTC (2026-11-26T09:30:00.123456+00:00)."""
    return value.astimezone(UTC).isoformat()


def _used_schemas(part: Any, schemas: dict[str, Any]) -> set[str]:
    """The names of the schemas `part` refers to, also through the schemas it refers to."""
    used: set[str] = set()
    pending = [part]
    while pending:
        value = pending.pop()
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            reference = value.get("$ref")
            if isinstance(reference, str) and reference.startswith(SCHEMA_REF):
                name = reference.removeprefix(SCHEMA_REF)
                if name in schemas and name not in used:
                    used.add(name)
                    pending.append(schemas[name])
            pending.extend(value.values())
    return used


def description(app: FastAPI) -> dict[str, Any]:
    """FastAPI's description of `app` (app.openapi(), which keeps it) with only the API: the paths
    under /api/ and the schemas they use. The pages and their forms are no part of the API."""
    full = app.openapi()
    paths = {path: item for path, item in full["paths"].items() if path.startswith("/api/")}
    components = dict(full.get("components", {}))
    schemas = components.get("schemas", {})
    components["schemas"] = {name: schemas[name] for name in sorted(_used_schemas(paths, schemas))}
    return {**full, "paths": paths, "components": components}


@router.get("/openapi.json")
def describe_api(request: Request, _caller: Viewer = Depends(require_principal(ANY_SCOPE))) -> JSONResponse:
    """The description of the API (OpenAPI 3) for a signed-in session or any valid key."""
    return JSONResponse(description(request.app))
