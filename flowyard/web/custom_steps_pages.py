# SPDX-License-Identifier: AGPL-3.0-or-later
"""Custom steps, a section of its own (plan 60; the owner, 7. 12.: a section of its own, not in Settings; moved from the
Settings tab of plan 59): the installed steps (Import, Install, Export, Edit, Delete), the drafts (New step, Open,
Delete) and the maker's page of a draft (a Vue app, frontend/src/maker/). Who may: custom_steps/rights.py only."""
from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import i18n, instance_settings
from ..credentials import kinds
from ..custom_steps import drafts, guide, registry, rights, store
from ..custom_steps import format as step_format
from ..i18n_keys import N_
from ..models import User
from ..projects import FieldProblem, Invalid
from . import credential_form, editor
from .api import custom_step_drafts
from .api.custom_step_drafts import require_installer, require_maker
from .base import DB, client_ip, render, require_csrf
from .forms import problems_of
from .overview import exact_time

router = APIRouter()
router.include_router(custom_step_drafts.router)  # the maker's API, mounted with its section
SECTION = "/custom-steps"
# Where a workflow uses a version (store.users), as the section says it
WHERE = {"uat": N_("UAT"), "production": N_("Production"), "newest": N_("newest version"),
         "run": N_("a run not finished"), "trash": N_("in the trash")}


def _examples() -> list[tuple[str, str]]:
    """The guide's examples, (name, what it does)."""
    return [(name, guide.EXAMPLE_NAMES[name]) for name in guide.EXAMPLES]


def _page(request: Request, db: Session, user: User, *, status_code: int = 200, problems: Any = None,
          open_form: str | None = None, form: dict[str, Any] | None = None) -> Response:
    zone = instance_settings.time_zone(db)
    installed = store.installed(db)
    return render(request, "custom-steps.html", {
        "section": "custom-steps", "here": SECTION, "custom_steps": installed, "where_names": WHERE,
        "examples": _examples(), "hosts_of": store.hosts_of, "unused_older": _unused_older(installed),
        "drafts": [{"draft": draft, "changed": exact_time(draft.updated_at, zone)} for draft in drafts.listed(db, user)],
        "may_install": rights.may_install(user), "problems": problems or [],
        "open_form": open_form, "form": form or {}}, status_code)


def _unused_older(installed: list[store.Installed]) -> dict[int, int]:
    """By the row of each step's newest version: how many of its older ones no workflow uses (Delete older versions)."""
    by_step: dict[str, list[store.Installed]] = {}
    for entry in installed:
        by_step.setdefault(entry.row.step_id, []).append(entry)
    found = {}
    for entries in by_step.values():
        *older, newest = sorted(entries, key=lambda entry: store.version_key(entry.row.version))
        found[newest.row.id] = sum(1 for entry in older if not entry.used_by)
    return found


def _refused(request: Request, db: Session, user: User, refused: Invalid, open_form: str | None = "import-step",
             form: dict[str, Any] | None = None) -> Response:
    """A refusal said on the page; a file's refusal opens Import again, a deletion's opens nothing (the owner, 7. 12.:
    Delete of a step in use opened Import a step too)."""
    db.rollback()
    problems = problems_of(refused, {"file": "step-file", "text": "new-text", "example": "new-example"})
    return _page(request, db, user, status_code=422, problems=problems, open_form=open_form, form=form)


@router.get(SECTION)
def custom_steps(request: Request, user: User = Depends(require_maker), db: Session = DB) -> Response:
    return _page(request, db, user)


def sign_in_kinds() -> list[dict[str, Any]]:
    """The kinds a custom step signs in with, by their names and the fields a person fills in in Credentials (the guide,
    the maker's Connect)."""
    return [{"kind": kind, "name": credential_form.TYPE_NAMES[kind],
             "fields": [credential_form.FIELD_NAMES[name] for name in kinds.FIELDS[kind]],
             "http": kind in step_format.HTTP_KINDS} for kind in step_format.CREDENTIAL_KINDS]


@router.get(f"{SECTION}/guide")
def custom_steps_guide(request: Request, _user: User = Depends(require_maker)) -> Response:
    """The guide (plan 61): the file key by key, the blocks, the sign-in kinds, the examples, a prompt for an AI."""
    return render(request, "custom-steps-guide.html", {
        "section": "custom-steps", "here": SECTION, "reference": guide.reference(), "kinds": sign_in_kinds(),
        "examples": _examples(),
        "prompt": guide.ai_prompt(), "block_kinds": step_format.BLOCK_KINDS, "limits": {
            "fields": step_format.MAX_FIELDS, "operations": step_format.MAX_OPERATIONS,
            "blocks": step_format.MAX_BLOCKS, "scripts": step_format.MAX_SCRIPTS, "script": step_format.MAX_SCRIPT,
            "hosts": step_format.MAX_HOSTS, "pages": step_format.MAX_PAGES}})


@router.get(f"{SECTION}/schema.json")
def custom_steps_schema(_user: User = Depends(require_maker)) -> Response:
    return Response(json.dumps(guide.schema(), indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'inline; filename="flowyard-custom-step.schema.json"'})


@router.get(SECTION + "/examples/{name}.json")
def custom_steps_example(name: str, _user: User = Depends(require_maker)) -> Response:
    if name not in guide.EXAMPLES:
        raise StarletteHTTPException(404)
    return file_answer(guide.EXAMPLES[name])


@router.post(f"{SECTION}/import")
def read_file(request: Request, _csrf: None = Depends(require_csrf), file: UploadFile | None = File(None),
              user: User = Depends(require_installer), db: Session = DB) -> Response:
    """A file read and summed up; nothing is installed yet."""
    raw = file.file.read() if file is not None else b""
    try:
        found = store.summary(drafts.read_json(raw, "file", step_format.NOT_A_STEP))
        store.same_there(db, found["data"])
    except Invalid as refused:
        return _refused(request, db, user, refused)
    return _page(request, db, user, form={"pending": found,  # without spaces (review of 55-59, M11): multipart back
                                          "file_json": json.dumps(found["data"], ensure_ascii=False,
                                                                  separators=(",", ":"))})


@router.post(f"{SECTION}/install")
def install(request: Request, _csrf: None = Depends(require_csrf), file_json: str = Form(""),
            user: User = Depends(require_installer), db: Session = DB) -> Response:
    try:
        store.install(db, user, drafts.read_json(file_json, "file", step_format.NOT_A_STEP), client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused)
    db.commit()
    registry.refresh(db)  # after the commit: a failed one leaves no step type behind (review of 55-59, M9)
    return RedirectResponse(f"{SECTION}?saved=custom_step_installed", status_code=303)


def file_answer(data: dict[str, Any]) -> Response:
    """A step's file to download, named by its id and version."""
    stem = re.sub(r"[^a-z0-9.-]+", "-", f"{data.get('id', 'step')}-{data.get('version', '')}".lower()).strip("-.")
    return Response(json.dumps(data, ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{stem or "step"}.flowyard-step.json"'})


@router.get(SECTION + "/{row_id}/export")
def export(request: Request, row_id: int, user: User = Depends(require_maker),
           db: Session = DB) -> Response:
    row = store.exported(db, user, row_id, client_ip(request))
    db.commit()
    return file_answer(row.data)


@router.post(SECTION + "/{row_id}/delete")
def delete(request: Request, row_id: int, _csrf: None = Depends(require_csrf),
           user: User = Depends(require_installer), db: Session = DB) -> Response:
    try:
        store.delete(db, user, row_id, client_ip(request))
    except Invalid as refused:
        return _refused(request, db, user, refused, open_form=None)
    db.commit()
    registry.refresh(db)
    return RedirectResponse(f"{SECTION}?saved=custom_step_deleted", status_code=303)


@router.post(SECTION + "/by-id/{step_id}/delete-unused")
def delete_unused(request: Request, step_id: str, _csrf: None = Depends(require_csrf),
                  user: User = Depends(require_installer), db: Session = DB) -> Response:
    """The unused older versions of a step, at once (plan 60, the owner, 7. 12.); the newest and those in use stay."""
    store.delete_unused(db, user, step_id[:80], client_ip(request))
    db.commit()
    registry.refresh(db)
    return RedirectResponse(f"{SECTION}?saved=custom_step_deleted", status_code=303)


NO_EXAMPLE = N_("Choose one of the examples.")


@router.post(f"{SECTION}/new")
def new_step(request: Request, _csrf: None = Depends(require_csrf), start: str = Form("empty"),
             example: str = Form(""), text: str = Form(""), user: User = Depends(require_maker),
             db: Session = DB) -> Response:
    """A new draft (plan 61): empty, from one of the guide's examples, or from a pasted file (an AI's answer)."""
    try:
        if start == "example":
            if example not in guide.EXAMPLES:
                raise Invalid([FieldProblem("example", NO_EXAMPLE)])
            data = guide.EXAMPLES[example]
        elif start == "paste":
            data = drafts.from_text(text)
        else:
            data = None
    except Invalid as refused:
        return _refused(request, db, user, refused, "new-step", {"start": start, "example": example, "text": text})
    draft = drafts.new(db, user, data=data)
    db.commit()
    return RedirectResponse(f"{SECTION}/drafts/{draft.id}", status_code=303)


@router.post(SECTION + "/{row_id}/edit")
def edit_step(row_id: int, _csrf: None = Depends(require_csrf), user: User = Depends(require_maker),
              db: Session = DB) -> Response:
    draft = drafts.from_installed(db, user, row_id)
    db.commit()
    return RedirectResponse(f"{SECTION}/drafts/{draft.id}", status_code=303)


@router.get(SECTION + "/drafts/{draft_id}")
def maker(request: Request, draft_id: int, user: User = Depends(require_maker),
          db: Session = DB) -> Response:
    draft = drafts.get(db, user, draft_id)
    return render(request, "custom-step-maker.html", {
        "section": "custom-steps", "draft": draft, "built": editor.built(editor.MAKER_ENTRY),
        "may_install": rights.may_install(user),
        "kinds": [{"kind": one["kind"], "label": i18n.translate(one["name"]),
                   "fields": [i18n.translate(field) for field in one["fields"]], "http": one["http"]}
                  for one in sign_in_kinds()]})


@router.post(SECTION + "/drafts/{draft_id}/delete")
def delete_draft(draft_id: int, _csrf: None = Depends(require_csrf), user: User = Depends(require_maker),
                 db: Session = DB) -> Response:
    drafts.delete(db, user, draft_id)
    db.commit()
    return RedirectResponse(f"{SECTION}?saved=custom_step_draft_deleted", status_code=303)
