# SPDX-License-Identifier: AGPL-3.0-or-later
"""The editor's pinned data, kept with the workflow (plan 53; runs/pins.py): sessions only."""
from __future__ import annotations

from typing import Any

from fastapi import Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ...models import User
from ...projects import MAX_ID
from ...runs import pins
from ..base import DB, require_user
from . import Body, routes, timestamp

router = routes()


class Pin(Body):
    outputs: Any
    from_run: int | None = None  # the run it was taken from, for the audit (security review of 1.1.2, M2)


@router.get("/workflows/{workflow_id}/pins")
def list_pins(workflow_id: int, user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """`files`: the run that holds each file of the pinned data, by the file's id (a run's address leads to it)."""
    found = pins.of_workflow(db, user, workflow_id)
    return {"pins": found, "files": pins.files_of(db, workflow_id, *found.values())}


@router.put("/workflows/{workflow_id}/pins/{node_id}")
def pin_step(workflow_id: int, node_id: str, body: Pin, user: User = Depends(require_user),
             db: Session = DB) -> dict[str, Any]:
    pins.pin(db, user, workflow_id, node_id, body.outputs, body.from_run)
    db.commit()
    return {"node_id": node_id, "outputs": body.outputs, "files": pins.files_of(db, workflow_id, body.outputs)}


@router.get("/workflows/{workflow_id}/pins/{node_id}/last-run")
def last_run(workflow_id: int, node_id: str, other_than: int | None = Query(None, ge=1, le=MAX_ID),
             user: User = Depends(require_user), db: Session = DB) -> Any:
    """The newest run (`other_than` that one) that gave the step's whole output (plan 75: Pin the last run's output); run null
    when none did (an answer, not a missing address: the editor's console stays clean)."""
    found = pins.last_run(db, user, workflow_id, node_id, other_than)
    return {"run": found["run"], "at": timestamp(found["at"])} if found else {"run": None, "at": None}


@router.delete("/workflows/{workflow_id}/pins/{node_id}", status_code=204)
def unpin_step(workflow_id: int, node_id: str, user: User = Depends(require_user),
               db: Session = DB) -> Response:
    pins.unpin(db, user, workflow_id, node_id)
    db.commit()
    return Response(status_code=204)
