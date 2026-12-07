# SPDX-License-Identifier: AGPL-3.0-or-later
"""/healthz: is the application up and can it reach its database (for Docker and monitors), and
when the process started (the page waiting for a restart compares it)."""
from __future__ import annotations

import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter()

# When this process started: a restart (os.execv) imports the module anew.
STARTED_AT = time.time()


@router.get("/healthz")
def healthz(request: Request) -> JSONResponse:
    try:
        with request.app.state.database.session() as session:
            session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - any failure means "database not reachable"
        return JSONResponse({"status": "error", "database": "error", "started": STARTED_AT}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok", "started": STARTED_AT})
