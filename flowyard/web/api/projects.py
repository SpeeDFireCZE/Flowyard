# SPDX-License-Identifier: AGPL-3.0-or-later
"""/api/v1/projects: the projects somebody sees, the team projects an admin of the
instance creates (R2, R6; anybody else gets 403 with the reason) and an owner of the project changes and deletes
(a member with a lower role gets 403, see flowyard.projects and flowyard.roles).

GET /api/v1/projects lists the default projects (one's personal project and the team projects
one sees); ?all=1 adds the personal projects of others for an admin (R5) and changes
nothing for anybody else. The two reads take an API key with the scope projects:read too: a
personal key reads what its owner sees, a service key the team projects only (R12).

A colour is "#rgb" or "#rrggbb" in any case and is answered as stored, "#rrggbb" in lowercase; a
new project without one gets a colour of its own, the one the form New project offers."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import projects
from ...models import Project, User
from ...principals import Viewer
from ..base import client_ip, get_db, require_principal, require_user
from . import Body, listing, timestamp

router = APIRouter(prefix="/api/v1")


class NewProject(Body):
    name: str
    color: str | None = None  # None: projects.suggest_color()
    description: str = ""


class ProjectChanges(Body):
    """What a change sets; a key left out (or null) keeps its value."""

    name: str | None = None
    color: str | None = None
    description: str | None = None


def project_json(project: Project, viewer: Viewer, workflow_count: int) -> dict[str, Any]:
    """A project as the API shows it; `label` is what the viewer calls it ("Personal" for one's
    own, "Personal: {name}" for another's, a team project's name), in the reader's language."""
    return {"id": project.id, "kind": project.kind, "name": project.name, "label": projects.label(project, viewer),
            "color": project.color, "description": project.description, "workflow_count": workflow_count,
            "created_at": timestamp(project.created_at), "updated_at": timestamp(project.updated_at)}


def _one(db: Session, viewer: Viewer, project: Project) -> dict[str, Any]:
    return project_json(project, viewer, projects.workflow_count(db, project.id, viewer))


@router.get("/projects")
def list_projects(include_all: bool = Query(False, alias="all"),
                  viewer: Viewer = Depends(require_principal("projects:read")),
                  db: Session = Depends(get_db)) -> dict[str, Any]:
    found = projects.visible_projects(db, viewer, include_others_personal=include_all)
    counts = projects.counts(db, viewer)
    return listing([project_json(project, viewer, counts.get(project.id, 0)) for project in found])


@router.post("/projects", status_code=201)
def create_project(request: Request, body: NewProject, user: User = Depends(require_user),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    project = projects.create_team(db, user, name=body.name, color=body.color, description=body.description,
                                   ip=client_ip(request))
    db.commit()
    return _one(db, user, project)


@router.get("/projects/{project_id}")
def get_project(project_id: int, viewer: Viewer = Depends(require_principal("projects:read")),
                db: Session = Depends(get_db)) -> dict[str, Any]:
    return _one(db, viewer, projects.get_visible(db, viewer, project_id))


@router.patch("/projects/{project_id}")
def change_project(request: Request, project_id: int, body: ProjectChanges, user: User = Depends(require_user),
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    current = projects.get_visible(db, user, project_id)
    project = projects.update(
        db, user, project_id, name=current.name if body.name is None else body.name,
        color=current.color if body.color is None else body.color,
        description=current.description if body.description is None else body.description, ip=client_ip(request))
    db.commit()
    return _one(db, user, project)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(request: Request, project_id: int, user: User = Depends(require_user),
                   db: Session = Depends(get_db)) -> Response:
    projects.delete(db, user, project_id, ip=client_ip(request))
    db.commit()
    return Response(status_code=204)
