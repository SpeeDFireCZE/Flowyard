# SPDX-License-Identifier: AGPL-3.0-or-later
"""The editor of a workflow (design of the editor, E1, E2, E5): /workflows/{id}/editor, the whole
page for the Vue app built into static/editor/ (found through Vite's manifest; without a build the
page says how to make one), and /editor-texts.json, the editor's texts in the reader's language.

Whoever sees the workflow opens the editor; below an editor of the workflow it is read only (the
app offers no store and no saving, and the server refuses a save anyway)."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from .. import __version__, i18n, projects, roles, workflows
from ..models import User
from .base import STATIC_DIR, DB, render, require_user
from .editor_texts import EDITOR_PLURALS, EDITOR_TEXTS

router = APIRouter()

MANIFEST = STATIC_DIR / "editor" / ".vite" / "manifest.json"
ENTRY = "src/main.js"
MAKER_ENTRY = "src/maker/main.js"  # the maker of custom steps (plan 60), a second entry of the same bundle


def built(name: str = ENTRY) -> dict[str, Any] | None:
    """The built editor's (or another entry's) script and style sheets ({"js", "css"}), None when it is not built;
    the style sheets of the parts it shares with another entry first (plan 60: the maker shares the editor's)."""
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        entry = manifest[name]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    sheets: list[str] = []

    def add(chunk: dict[str, Any], seen: set[str]) -> None:
        for imported in chunk.get("imports", []):
            if imported not in seen and imported in manifest:
                seen.add(imported)
                add(manifest[imported], seen)
        sheets.extend(sheet for sheet in chunk.get("css", []) if sheet not in sheets)

    add(entry, set())
    return {"js": entry["file"], "css": sheets}


def of_another_version() -> bool:
    """Whether the built editor is another version's: an update from 1.2.2 or before installed the new server alone."""
    if built() is None:
        return False
    try:
        return MANIFEST.with_name("version.txt").read_text(encoding="utf-8").strip() != __version__
    except OSError:  # built before there was the file
        return True


def editor_context(db: Session, user: User, workflow: Any) -> dict[str, Any]:
    """What editor.html needs; a run's address (web/runs.py) adds the run's breakdown to it."""
    role = roles.workflow_role(db, user, workflow)
    return {"workflow": workflow, "built": built(),
            "read_only": not roles.at_least(role, "editor"),
            "may_run": roles.at_least(role, "runner"),  # design of runs, B3
            "project_label": projects.label(workflow.project, user),
            "project_visible": roles.effective_role(db, user, workflow.project) is not None}


@router.get("/workflows/{workflow_id}/editor")
def editor(request: Request, workflow_id: int, user: User = Depends(require_user),
           db: Session = DB) -> Response:
    """The editor; ?runs=1 and ?run=<id> open its tab Runs (the app reads the address; plan 16). ?embed=1: only the
    tab Runs, for the Runs window of the workflow's page (plan 28c), the one answer Flowyard's own pages may frame."""
    embed = request.query_params.get("embed") == "1"
    answer = render(request, "editor.html", {**editor_context(db, user, workflows.get_visible(db, user, workflow_id)),
                                             "embed": embed})
    if embed:
        from . import SECURITY_HEADERS  # the app's headers, with framing by the same origin only

        answer.headers["Content-Security-Policy"] = SECURITY_HEADERS["Content-Security-Policy"].replace(
            "frame-ancestors 'none'", "frame-ancestors 'self'")
        answer.headers["X-Frame-Options"] = "SAMEORIGIN"
    return answer


@router.get("/editor-texts.json")
def editor_texts(user: User = Depends(require_user)) -> dict[str, str]:
    language = i18n.current_language()
    forms = i18n.PLURAL_TAGS.get(language, i18n.PLURAL_TAGS[i18n.SOURCE_LANGUAGE])
    samples = {"one": 1, "few": 2, "many": 5, "other": 5}  # a whole number of each form (cs, en)
    plurals = {f"{key}_{form}": i18n.translate_plural(key, samples.get(form, 5), language, count="{count}")
               for key in EDITOR_PLURALS for form in forms}
    return {**{key: i18n.translate(key) for key in EDITOR_TEXTS}, **plurals}
