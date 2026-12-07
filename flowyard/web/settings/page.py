# SPDX-License-Identifier: AGPL-3.0-or-later
"""The settings page: one tab per section (Interface, Users, Groups, Sign-in, API, Log, Updates, Trash), each section its cards
(templates/settings/<section>.html), for the admins of the instance.

Each section module gives what its template needs through a function registered with
@section(key); a refused form of a section renders the page again through settings_page() with its
problems, the dialog to draw open (`open_form`) and what was typed (`form`)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from ...models import User
from ..base import get_db, render, require_instance_admin
from ..forms import Problem

router = APIRouter()

# The sections of the page in the order of their tabs (/settings?section=<key>); the template
# names them. An unknown or missing section shows the first one.
SECTIONS = ("interface", "users", "groups", "sign-in", "email", "notifications", "api", "secret-stores",
            "runs", "tasks", "database", "log", "updates", "trash")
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


def whole_number(text: str, allowed: tuple[int, int]) -> int | None:
    """A whole number within `allowed`, written with digits only; None for anything else."""
    text = text.strip()
    if not (text.isascii() and text.isdigit() and len(text) <= 6):
        return None
    value = int(text)
    return value if allowed[0] <= value <= allowed[1] else None


def settings_page(request: Request, db: Session, user: User, tab: str = SECTIONS[0], *,
                  problems: list[Problem] | None = None, status_code: int = 200, open_form: str | None = None,
                  form: dict[str, Any] | None = None) -> Response:
    tab = tab if tab in SECTIONS else SECTIONS[0]
    return render(request, "settings/page.html", {
        # here: the theme switch of a refused form comes back to this tab, not to the first one
        "section": "settings", "tab": tab, "here": f"/settings?section={tab}", **_contexts[tab](request, db, user),
        "problems": problems or [], "open_form": open_form, "form": form or {},
    }, status_code)


@router.get("/settings")
def settings(request: Request, section: str = "", user: User = Depends(require_instance_admin),
             db: Session = Depends(get_db)) -> Response:
    if section == "custom-steps":  # a section of its own since plan 60 (the owner, 7. 12.)
        return RedirectResponse("/custom-steps", status_code=303)
    return settings_page(request, db, user, section)
