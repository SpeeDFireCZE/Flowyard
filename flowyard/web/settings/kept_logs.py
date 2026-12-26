# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the pages of the two logs that are kept in the database share, the API's (log.py) and the audit (audit_log.py): the
addresses that keep the filter, and the download as text."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ...api_log import Page
from ...log_rotation import text_line
from ...text_keys import without_control_characters


def links(name: str, asked: dict[str, Any], found: Page) -> dict[str, str | None]:
    """Where the page `found` of a log leads with the same filter (`asked`: the fields of its form, None or "" for one left
    empty): its download, the page before it and the one after."""
    filters = {field: value for field, value in asked.items() if value not in (None, "")}

    def page(number: int) -> str:
        query = {"section": "log", "log_kind": name, **filters, **({"log_page": number} if number > 1 else {})}
        return f"/settings?{urlencode(query)}#{name}-log"

    return {"download": f"/settings/log/{name}/download" + (f"?{urlencode(filters)}" if filters else ""),
            "previous": page(found.page - 1) if found.page > 1 else None,
            "next": page(found.page + 1) if found.page < found.pages else None}


def typed(query: Any, field: str, longest: int) -> str:
    """What the address has in a text field of the filter, without what nobody types (PostgreSQL takes no NUL)."""
    return without_control_characters(query.get(field, "")).strip()[:longest]


def download(request: Request, name: str, columns: Sequence[str],
             lines: Callable[[Session], Iterable[Sequence[str]]]) -> StreamingResponse:
    """A log as text: its columns, then the values of each of its `lines`, read in a session of their own: the request's is
    closed before a streamed answer is sent."""
    def text() -> Iterator[bytes]:
        yield text_line(columns)
        with request.app.state.database.session() as db:
            yield from map(text_line, lines(db))

    return StreamingResponse(text(), media_type="text/plain; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{name}-log.txt"'})
