# SPDX-License-Identifier: AGPL-3.0-or-later
"""A field's choices loaded from the service with the step's credential (plan 67; flowyard.lookups)."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from ... import lookups
from ...engine import StepFailed
from ...models import User
from ...projects import FieldProblem, Invalid
from ..base import get_db, require_user

router = APIRouter(prefix="/api/v1")


@router.get("/lookups")
def load_choices(request: Request, workflow: int = Query(..., ge=1), type: str = Query(..., max_length=64),  # noqa: A002
                 param: str = Query(..., max_length=64), credential: int = Query(..., ge=1),
                 params: str = Query("{}", max_length=4000), user: User = Depends(require_user),
                 db: Session = Depends(get_db)) -> dict[str, Any]:
    """{"choices": [{value, label}]}; 422 with why, in words (a sync route: the service is called off the loop)."""
    try:
        given = json.loads(params)
    except ValueError:
        given = {}
    try:
        found = lookups.choices(db, request.app.state.secret_box, user, workflow, type, param, credential,
                                given if isinstance(given, dict) else {})
    except StepFailed as failed:
        raise Invalid([FieldProblem(param, failed.message, failed.values)]) from None
    return {"choices": found}
