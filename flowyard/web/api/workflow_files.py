# SPDX-License-Identifier: AGPL-3.0-or-later
"""A workflow exported and imported (plan 58; flowyard/workflow_files.py): sessions only."""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import audit, definitions, foreign, i18n, instance_settings, nodes, step_versions, workflow_files, workflow_versions, workflows
from ...i18n_keys import N_
from ...models import User
from ...projects import FieldProblem, Invalid
from ..base import DB, client_ip, require_user
from . import Body, routes

router = routes()
IN_STEP = N_("Step “{step}”: {problem}")


def export_answer(db: Session, user: User, workflow_id: int, structure_only: bool, ip: str | None) -> Response:
    """The workflow's newest version as a file to download (the API's and the page's)."""
    version, workflow = workflow_versions.latest(db, user, workflow_id)
    data = workflow_files.to_file(workflow.name, version.definition, structure_only=structure_only)
    audit.record(db, "workflow.exported", actor=user, target_type="workflow", target_id=workflow.id,
                 details={"structure_only": structure_only}, ip=ip)
    db.commit()
    return _download(workflow.name, data)


def _download(name: str, data: dict[str, Any]) -> Response:
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{_file_name(name)}"'})


def _file_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "workflow"
    return f"{stem[:80]}.flowyard-workflow.json"


def _of_step(definition: dict[str, Any], problem: definitions.Problem) -> FieldProblem:
    """What does not fit in a file, with the step it is in, and the field."""
    step = next((one for one in definition["nodes"] if one["id"] == problem.node_id), None)
    if step is None:
        return FieldProblem("file", problem.message, problem.values)
    said = i18n.translate_with(problem.message, None, **problem.values)
    label = next((one["label"] for one in nodes.REGISTRY[step["type"]].params if one["name"] == problem.field), None)
    return FieldProblem("file", IN_STEP, {"step": step["name"], "problem": f"{i18n.translate(label)}: {said}" if label else said})


def imported(db: Session, user: User, project_id: int | None, file: Any, ip: str | None, name: str | None = None) -> int:
    """A new workflow from a file, its content saved to UAT (never to production); Invalid when the file is none.
    `name`: the one asked at the import (the owner, 7. 12.); empty, the file's."""
    found, definition = workflow_files.read_file(file, instance_settings.time_zone(db).key)
    for step, path, new in workflow_versions.free_paths(db, definition):
        workflow_files.add_note(definition, step, i18n.translate_with(foreign.OTHER_PATH, None, path=path, new=new))
    name = (name or "").strip() or found
    workflow = workflows.create(db, user, name=name, project_id=project_id, ip=ip)
    version, _found = workflow_versions.latest(db, user, workflow.id)
    try:
        workflow_versions.save(db, user, workflow.id, target="uat", base_version=version.number,
                               definition=definition, ip=ip)
    except workflow_versions.DefinitionRefused as refused:
        raise Invalid([_of_step(definition, problem) for problem in refused.problems]) from None
    audit.record(db, "workflow.imported", actor=user, target_type="workflow", target_id=workflow.id,
                 details={"name": name}, ip=ip)
    return workflow.id


@router.get("/workflows/{workflow_id}/export")
def export_workflow(request: Request, workflow_id: int, structure_only: bool = True,
                    user: User = Depends(require_user), db: Session = DB) -> Response:
    return export_answer(db, user, workflow_id, structure_only, client_ip(request))


class StepsFileBody(Body):
    definition: Any
    structure_only: bool = True
    whole: bool | None = None  # none: the editor of 1.2.2, left by an update that did not build it; it saves the answer as it is


@router.post("/workflows/{workflow_id}/steps-file")
def steps_file(request: Request, workflow_id: int, body: StepsFileBody, user: User = Depends(require_user),
               db: Session = DB) -> Any:
    """{name, file}: what the editor shows (`whole`: the unsaved changes or the older version too) or the steps chosen in
    it (plan 78) as a file, made as an export is: never a credential, with the settings no address; it reads back as a
    workflow's file."""
    workflow, definition = workflows.get_visible(db, user, workflow_id), step_versions.upgrade(body.definition)
    errors, _unfinished = definitions.check(definition, full=False)
    if any(problem.message in definitions.NO_DEFINITION for problem in errors):
        raise Invalid([FieldProblem("definition", problem.message, problem.values) for problem in errors])
    data = workflow_files.to_file(workflow.name, definition, structure_only=body.structure_only)
    audit.record(db, "workflow.exported" if body.whole else "workflow.steps_exported", actor=user, target_type="workflow",
                 target_id=workflow.id, details={"structure_only": body.structure_only, "steps": len(data["definition"]["nodes"])},
                 ip=client_ip(request))
    db.commit()
    if body.whole is None:
        return _download(f"{workflow.name}-steps", data)
    return {"name": _file_name(workflow.name if body.whole else f"{workflow.name}-steps"), "file": data}


class ReadBody(Body):
    file: Any


@router.post("/steps-file/read")
def read_steps_file(body: ReadBody, _user: User = Depends(require_user), db: Session = DB) -> dict[str, Any]:
    """A file's steps for the editor to paste into the open workflow (plan 78): checked as an import is, without
    credentials; Invalid says why it is none."""
    name, definition = workflow_files.read_file(body.file, instance_settings.time_zone(db).key)
    return {"name": name, "definition": definition}


class ImportBody(Body):
    project_id: int | None = None
    name: str | None = None  # the new workflow's name; none: the file's (checked as any workflow's name)
    file: Any


@router.post("/workflows/import", status_code=201)
def import_workflow(request: Request, body: ImportBody, user: User = Depends(require_user),
                    db: Session = DB) -> dict[str, Any]:
    made = imported(db, user, body.project_id, body.file, client_ip(request), name=body.name)
    db.commit()
    return {"id": made}
