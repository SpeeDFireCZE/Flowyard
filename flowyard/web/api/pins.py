# SPDX-License-Identifier: AGPL-3.0-or-later
"""The editor's pinned data, kept with the workflow (plan 53; runs/pins.py): sessions only."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ...models import User
from ...runs import pins
from ..base import get_db, require_user
from . import Body, timestamp

router = APIRouter(prefix="/api/v1")


class Pin(Body):
    outputs: Any
    from_run: int | None = None  # the run it was taken from, for the audit (security review of 1.1.2, M2)


@router.get("/workflows/{workflow_id}/pins")
def list_pins(workflow_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"pins": pins.of_workflow(db, user, workflow_id)}


@router.put("/workflows/{workflow_id}/pins/{node_id}")
def pin_step(workflow_id: int, node_id: str, body: Pin, user: User = Depends(require_user),
             db: Session = Depends(get_db)) -> dict[str, Any]:
    pins.pin(db, user, workflow_id, node_id, body.outputs, body.from_run)
    db.commit()
    return {"node_id": node_id, "outputs": body.outputs}


@router.get("/workflows/{workflow_id}/pins/{node_id}/last-run")
def last_run(workflow_id: int, node_id: str, user: User = Depends(require_user), db: Session = Depends(get_db)) -> Any:
    """The newest run that gave the step's whole output (plan 75: Pin the last run's output); run null when none did
    (an answer, not a missing address: the editor's console stays clean)."""
    found = pins.last_run(db, user, workflow_id, node_id)
    return {"run": found["run"], "at": timestamp(found["at"])} if found else {"run": None, "at": None}


@router.delete("/workflows/{workflow_id}/pins/{node_id}", status_code=204)
def unpin_step(workflow_id: int, node_id: str, user: User = Depends(require_user),
               db: Session = Depends(get_db)) -> Response:
    pins.unpin(db, user, workflow_id, node_id)
    db.commit()
    return Response(status_code=204)
