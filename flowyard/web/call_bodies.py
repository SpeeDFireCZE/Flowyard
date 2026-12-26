# SPDX-License-Identifier: AGPL-3.0-or-later
"""The body of a call from outside (a webhook's, a form's send), read as it comes and counted, chunked or not: past its
cap it is TooLarge and nothing runs. JSON, a form's fields or a text by the Content-Type it names, and the files it
carries; any other body is one file. What cannot be read as it says is Unreadable, never an unhandled error."""
from __future__ import annotations

import io
import tempfile
from typing import Any

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import FormParser, MultiPartException, MultiPartParser

from .. import charsets, strict_json
from .body_limit import named_charset, strange_charset

MAX_BODY = 2 * 2**20  # a body that is no form with files
MAX_FIELDS = 1000
MAX_FILES = 100
REPLAYED = 2**18  # the piece of a kept body given again at a time
MULTIPART = "multipart/form-data"
URLENCODED = "application/x-www-form-urlencoded"
TEXT_TYPES = ("text/", "application/xml")
NO_JSON = "the body is no JSON"
NO_FORM = "the form is not valid"
TOO_DEEP = "the body nests too deeply"

File = tuple[str, str, str, Any]  # its field, its name, its type and what reads it


class TooLarge(Exception):
    pass


class Unreadable(Exception):
    """The body is not what it says it is: why, for the sender and the log."""


def kind_of(request: Request) -> str:
    """The body's type without its parameters."""
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


class _FormParser(MultiPartParser):
    """starlette's parser of a multipart form that counts its text fields together: past MAX_BODY, TooLarge (review of
    plan 13, C1). It reads `_current_part` of starlette's parser, which
    test_a_form_is_capped_by_a_file_and_its_text_fields_by_the_body_cap pins."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fields_seen = 0

    async def parse(self) -> FormData:
        if strange_charset(self.headers["Content-Type"]):  # as body_limit.py refuses it; here whoever let it through
            raise MultiPartException("an encoding no text is written in")
        return await super().parse()

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._current_part.file is None:
            self.fields_seen += end - start
            if self.fields_seen > MAX_BODY:
                raise TooLarge()
        super().on_part_data(data, start, end)


async def kept(request: Request, cap: int) -> tuple[Any, Request]:
    """The body as it came (a signature is of these bytes; plan 40), at most `cap`, kept in a file that is in memory
    only up to MAX_BODY (audit of 5. 12., execution I2: a caller who had proved nothing yet made Flowyard hold a
    hundred megabytes, twice), and a request that gives it again for the body's reading. The caller closes the file."""
    body = tempfile.SpooledTemporaryFile(max_size=MAX_BODY)  # noqa: SIM115 - closed by the caller
    size = 0
    try:
        async for chunk in _limited(request, cap).stream():
            size += len(chunk)
            if getattr(body, "_rolled", True) or size > MAX_BODY:  # on disk (or about to be): off the event loop
                await run_in_threadpool(body.write, chunk)
            else:
                body.write(chunk)
    except BaseException:
        body.close()
        raise
    given = 0

    def piece(start: int) -> bytes:
        body.seek(start)
        return body.read(REPLAYED)

    async def again() -> dict[str, Any]:
        nonlocal given
        data = await run_in_threadpool(piece, given) if given < size else b""
        given += len(data)
        return {"type": "http.request", "body": data, "more_body": given < size}

    return body, Request(request.scope, again)


def _limited(request: Request, cap: int) -> Request:
    """The request with its body's bytes counted: TooLarge past `cap`."""
    seen = 0

    async def counted() -> Any:
        nonlocal seen
        message = await request.receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > cap:
                raise TooLarge()
        return message

    return Request(request.scope, counted)


def add_value(values: dict[str, Any], name: str, value: Any) -> None:
    """A name given once holds its value, a name given more often the list of them."""
    if name not in values:
        values[name] = value
    elif isinstance(values[name], list):
        values[name].append(value)
    else:
        values[name] = [values[name], value]


async def _form(request: Request, kind: str, file_max: int) -> tuple[dict[str, Any], list[File]]:
    if kind == MULTIPART:
        limited = _limited(request, file_max + MAX_BODY)
        parser: Any = _FormParser(limited.headers, limited.stream(), max_files=MAX_FILES, max_fields=MAX_FIELDS,
                                  max_part_size=MAX_BODY)
    else:
        parser = FormParser(request.headers, _limited(request, MAX_BODY).stream(), max_fields=MAX_FIELDS,
                            max_part_size=MAX_BODY)
    data: dict[str, Any] = {}
    files = []
    for name, value in (await parser.parse()).multi_items():
        if isinstance(value, UploadFile):
            files.append((name, value.filename or name, value.content_type or "application/octet-stream", value.file))
        else:
            add_value(data, name, value)
    return data, files


async def read(request: Request, file_max: int) -> tuple[Any, list[File]]:
    """The body as data and the files of the call; a form's files up to `file_max` together."""
    kind = kind_of(request)
    if kind in (MULTIPART, URLENCODED):
        try:
            return await _form(request, kind, file_max)
        except (MultiPartException, ValueError):  # ValueError: an encoding the fields are not in
            raise Unreadable(NO_FORM) from None
    raw = b"".join([chunk async for chunk in _limited(request, MAX_BODY).stream()])
    if not raw:
        return {}, []
    if kind == "application/json" or kind.endswith("+json"):
        try:
            return strict_json.loads(raw), []
        except ValueError:  # UnicodeDecodeError too
            raise Unreadable(NO_JSON) from None
    if kind.startswith(TEXT_TYPES) or not kind:
        named = named_charset(request.headers.get("content-type", ""))
        return raw.decode(charsets.of_text(named) or "utf-8", errors="replace"), []
    return None, [("body", "body", kind, io.BytesIO(raw))]
