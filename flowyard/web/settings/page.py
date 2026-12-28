# SPDX-License-Identifier: AGPL-3.0-or-later
"""The settings page: one tab per section (SECTIONS), each section its cards (templates/settings/<section>.html), for
the admins of the instance.

Each section module gives what its template needs through a function registered with
@section(key); a form of a section that was taken goes back to it (back()), a refused one draws the page again
(refused())."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ... import i18n
from ...models import User
from ..base import DB, render, require_instance_admin
from ..forms import Problem, opened_dialog

router = APIRouter()

# The sections of the page in the order of their tabs (/settings?section=<key>); the template
# names them. An unknown or missing section shows the first one.
SECTIONS = ("interface", "users", "groups", "sign-in", "email", "notifications", "api", "secret-stores",
            "runs", "files", "tasks", "database", "log", "updates", "trash")
Context = Callable[[Request, Session, User], dict[str, Any]]
_contexts: dict[str, Context] = {}


def section(key: str) -> Callable[[Context], Context]:
    """Register what the section `key` gives its template."""
    if key not in SECTIONS:
        raise ValueError(f"unknown section {key!r}")

    def register(context: Context) -> Context:
        _contexts[key] = context
        return context

    return register


def size_text(size: int) -> str:
    for unit, factor in (("GB", 2**30), ("MB", 2**20), ("kB", 2**10)):
        if size >= factor:
            return f"{i18n.decimal(size / factor)} {unit}"
    return f"{size} B"


def settings_page(request: Request, db: Session, user: User, tab: str = SECTIONS[0], *,
                  problems: list[Problem] | None = None, status_code: int = 200, open_form: str | None = None,
                  form: dict[str, Any] | None = None) -> Response:
    """The page at the section `tab`: `open_form`, the dialog to draw open; `form`, what was typed."""
    tab = tab if tab in SECTIONS else SECTIONS[0]
    return render(request, "settings/page.html", {
        # here: the theme switch of a refused form comes back to this tab, not to the first one
        "section": "settings", "tab": tab, "here": f"/settings?section={tab}", **_contexts[tab](request, db, user),
        "problems": problems or [], "open_form": open_form, "form": form or {},
    }, status_code)


def refused(request: Request, db: Session, user: User, tab: str, problems: list[Problem], *, dialog: str | None = None,
            form: dict[str, Any] | None = None, status_code: int = 422) -> Response:
    """The section again after a refused form, what the request wrote undone: its problems, its `dialog` open when one
    of them is at a field of it, and what was typed."""
    db.rollback()
    return settings_page(request, db, user, tab, problems=problems, status_code=status_code, form=form,
                         open_form=opened_dialog(dialog, problems))


def back(tab: str, code: str, anchor: str = "") -> RedirectResponse:
    """To the section, with the toast of `code` (forms.SAVED_MESSAGES)."""
    return RedirectResponse(f"/settings?section={tab}&saved={code}" + (f"#{anchor}" if anchor else ""), status_code=303)


@router.get("/settings")
def settings(request: Request, section: str = "", user: User = Depends(require_instance_admin),
             db: Session = DB) -> Response:
    return settings_page(request, db, user, section)
