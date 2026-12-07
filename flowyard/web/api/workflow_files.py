# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow exported and imported (plan 58; flowyard/workflow_files.py): sessions only."""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import __version__, audit, workflow_files, workflow_versions, workflows
from ...models import User
from ...projects import FieldProblem, Invalid
from ..base import client_ip, get_db, require_user
from . import Body

router = APIRouter(prefix="/api/v1")


def export_answer(db: Session, user: User, workflow_id: int, structure_only: bool, ip: str | None) -> Response:
    """The workflow's newest version as a file to download (the API's and the page's)."""
    version, workflow = workflow_versions.latest(db, user, workflow_id)
    data = workflow_files.to_file(workflow.name, version.definition, structure_only=structure_only,
                                  version=__version__)
    audit.record(db, "workflow.exported", actor=user, target_type="workflow", target_id=workflow.id,
                 details={"structure_only": structure_only}, ip=ip)
    db.commit()
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", workflow.name).strip("-.") or "workflow"
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{stem[:80]}.flowyard-workflow.json"'})


def imported(db: Session, user: User, project_id: int | None, file: Any, ip: str | None, name: str | None = None) -> int:
    """A new workflow from a file, its content saved to UAT (never to production); Invalid when the file is none.
    `name`: the one asked at the import (the owner, 7. 12.); empty, the file's."""
    found, definition = workflow_files.read_file(file)
    name = (name or "").strip() or found
    workflow = workflows.create(db, user, name=name, project_id=project_id, ip=ip)
    version, _found = workflow_versions.latest(db, user, workflow.id)
    try:
        workflow_versions.save(db, user, workflow.id, target="uat", base_version=version.number,
                               definition=definition, ip=ip)
    except workflow_versions.DefinitionRefused as refused:
        raise Invalid([FieldProblem("file", problem.message, problem.values) for problem in refused.problems]) \
            from None
    audit.record(db, "workflow.imported", actor=user, target_type="workflow", target_id=workflow.id,
                 details={"name": name}, ip=ip)
    return workflow.id


@router.get("/workflows/{workflow_id}/export")
def export_workflow(request: Request, workflow_id: int, structure_only: bool = True,
                    user: User = Depends(require_user), db: Session = Depends(get_db)) -> Response:
    return export_answer(db, user, workflow_id, structure_only, client_ip(request))


class ImportBody(Body):
    project_id: int | None = None
    name: str | None = None  # the new workflow's name; none: the file's (checked as any workflow's name)
    file: Any


@router.post("/workflows/import", status_code=201)
def import_workflow(request: Request, body: ImportBody, user: User = Depends(require_user),
                    db: Session = Depends(get_db)) -> dict[str, Any]:
    made = imported(db, user, body.project_id, body.file, client_ip(request), name=body.name)
    db.commit()
    return {"id": made}
