# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one HTTP client of runs (design of runs, B6, B12): every target and every redirect passes the
SSRF guard first and the connection goes to the address it approved (guard.py). An answer becomes
data (JSON), text, or a file streamed to the run's file store; an answer that is no file is read
into memory up to MAX_ANSWER_BYTES. Failures are RequestFailed with a kind the step says in words."""
# The sending and reading are adapted from the prototype (spike/flowyard_spike/engine/nodes/
# http_request.py, same author); files and the choice of the answer's form are new.
from __future__ import annotations

import dataclasses
import json
import re
import time
from collections.abc import Callable, Iterator
from typing import Any, BinaryIO
from urllib.parse import urlencode

import httpx

from .guard import BlockedTarget, GuardScope, HttpGuard, PinnedTransport

MAX_ANSWER_BYTES = 10 * 2**20
MAX_REDIRECTS = 5
ANSWER_FORMS = ("auto", "json", "text", "file")
TEXT_TYPES = re.compile(r"^(text/|application/(xml|javascript|x-www-form-urlencoded)$|.+\+xml$)")
JSON_TYPES = re.compile(r"^application/(json|.+\+json)$")
DISPOSITION_NAME = re.compile(r"""filename\s*=\s*"?([^";]+)"?""", re.IGNORECASE)


class RequestFailed(Exception):
    """kind: bad_url, blocked, timeout, failed, too_big, redirects or not_json; values fill the
    step's sentence for it."""

    def __init__(self, kind: str, **values: Any) -> None:
        super().__init__(kind)
        self.kind = kind
        self.values = values


@dataclasses.dataclass
class Answer:
    status: int
    headers: dict[str, str]  # lower-case names, without set-cookie
    body: Any  # JSON data or text; None when the answer became a file
    file: Any = None  # what to_file gave (a FileRef)


def as_sent(url: str) -> str:
    """The URL as httpx sends it (dot segments removed, what needs it quoted): a signature over it holds (Akamai's
    EdgeGrid; review of plan 37)."""
    return str(httpx.URL(url))


def checked_url(url: Any) -> str:
    """The URL of a request: http(s) with a host and no spaces, else RequestFailed(bad_url)."""
    if not isinstance(url, str) or not url.strip().lower().startswith(("http://", "https://")) \
            or any(char.isspace() for char in url.strip()):
        raise RequestFailed("bad_url", url=str(url)[:200])
    try:
        if not httpx.URL(url.strip()).host:
            raise RequestFailed("bad_url", url=url[:200])
    except httpx.InvalidURL:
        raise RequestFailed("bad_url", url=url[:200]) from None
    return url.strip()


HOST_HEADER = "the Host header is taken from the address and cannot name another host"


def _own_host_only(headers: list[tuple[str, str]], target: httpx.URL) -> None:
    """A Host header may only say what the address says (security audit of 12. 12.): where a call may go, and where a
    credential may go, is checked on the address, and a server behind it routes by Host. The same server however it
    is written: with its port (the address's, or the scheme's own), an international name either way."""
    default = {"http": 80, "https": 443}.get(target.scheme)
    for name, value in headers:
        if str(name).strip().lower() != "host":
            continue
        try:
            said = httpx.URL(f"{target.scheme}://{str(value).strip()}")
            same = said.raw_host.lower() == target.raw_host.lower() and bool(said.raw_host) \
                and (said.port or default) == (target.port or default) \
                and not said.userinfo and said.raw_path in (b"", b"/")
        except (httpx.InvalidURL, ValueError, UnicodeError):
            same = False
        if not same:
            raise RequestFailed("blocked", detail=HOST_HEADER)


class _Stream:
    """The body of an answer as a file to read, within the deadline."""

    def __init__(self, chunks: Iterator[bytes], deadline: float, seconds: float) -> None:
        self.chunks, self.deadline, self.seconds, self.left = chunks, deadline, seconds, b""

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self.left) < size:
            if time.monotonic() > self.deadline:
                raise RequestFailed("timeout", seconds=self.seconds)
            try:
                self.left += next(self.chunks)
            except StopIteration:
                break
        if size < 0:
            taken, self.left = self.left, b""
        else:
            taken, self.left = self.left[:size], self.left[size:]
        return taken


def _keeps_secrets(first_scheme: str, scheme: str, host: str, keep: Callable[[str], bool] | None) -> bool:
    """Whether a redirect keeps a credential's header: to a host it may go to, never from https to http."""
    return keep is not None and keep(host) and not (first_scheme == "https" and scheme != "https")


def _send(client: httpx.Client, request: httpx.Request, scope: GuardScope,
          rewind: Callable[[], None] | None = None, secret_headers: tuple[str, ...] = (),
          keep_secrets: Callable[[str], bool] | None = None,
          only_hosts: Callable[[str], bool] | None = None) -> httpx.Response:
    first_scheme = request.url.scheme
    for hop in range(MAX_REDIRECTS + 1):
        if hop and rewind is not None:
            rewind()  # a 307/308 sends the body again: a file from its start (review of plan 12, M7)
        if hop and secret_headers and not _keeps_secrets(first_scheme, request.url.scheme, request.url.host, keep_secrets):
            for name in secret_headers:  # a credential's values never follow to a host they may not go to
                request.headers.pop(name, None)
        try:
            scope.check_url(request.url)
        except BlockedTarget as blocked:
            raise RequestFailed("blocked", detail=str(blocked)) from None
        if only_hosts is not None and not only_hosts(request.url.host):  # every hop (a custom step's list, plan 59)
            raise RequestFailed("not_listed", host=request.url.host)
        response = client.send(request, stream=True, follow_redirects=False)
        if response.next_request is None:
            return response
        response.close()
        request = response.next_request
    raise RequestFailed("redirects", count=MAX_REDIRECTS)


def _headers(response: httpx.Response) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in response.headers.multi_items():
        key = name.lower()
        if key != "set-cookie":  # a session somebody else's server gave: never into the data of a run
            found[key] = f"{found[key]}, {value}" if key in found else value
    return found


def _file_name(response: httpx.Response) -> str:
    match = DISPOSITION_NAME.search(response.headers.get("content-disposition", ""))
    if match:
        return match.group(1).strip()
    last = response.url.path.rstrip("/").rsplit("/", 1)[-1]
    return last or "download"


def _text(raw: bytes, response: httpx.Response) -> str:
    try:
        return raw.decode(response.charset_encoding or "utf-8", errors="replace") if raw else ""
    except LookupError:  # a charset Python does not know
        return raw.decode("utf-8", errors="replace")


def _read(response: httpx.Response, form: str, to_file: Callable[[BinaryIO, str, str], Any], deadline: float,
          seconds: float, fail_status: bool = False) -> Answer:
    kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    status, headers = response.status_code, _headers(response)
    chunks = response.iter_bytes()
    if fail_status and status >= 400:  # the item fails: no file kept for it, only a little to say
        raw = b""
        for chunk in chunks:
            raw += chunk
            if len(raw) >= 2048:
                break
        return Answer(status, headers, _text(raw[:2048], response))
    if form == "file" or (form == "auto" and kind and not JSON_TYPES.match(kind) and not TEXT_TYPES.match(kind)):
        stream = _Stream(chunks, deadline, seconds)
        return Answer(status, headers, None, to_file(stream, _file_name(response), kind or "application/octet-stream"))
    content, size = [], 0
    for chunk in chunks:
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            raise RequestFailed("too_big", mb=MAX_ANSWER_BYTES // 2**20)
        if time.monotonic() > deadline:
            raise RequestFailed("timeout", seconds=seconds)
        content.append(chunk)
    raw = b"".join(content)
    text = _text(raw, response)
    if form == "text":
        return Answer(status, headers, text)
    if form == "json" or (kind and JSON_TYPES.match(kind)) or not kind:
        try:
            return Answer(status, headers, json.loads(raw) if raw else None)
        except (ValueError, RecursionError):
            if form == "json":
                raise RequestFailed("not_json") from None
    return Answer(status, headers, text)


def send(method: str, url: str, *, params: list[tuple[str, str]], headers: list[tuple[str, str]],
         json_body: Any = None, content: BinaryIO | None = None, data: dict[str, str] | None = None,
         files: dict[str, tuple[str, BinaryIO, str]] | None = None, timeout: float, allowed: list[str],
         form: str = "auto", to_file: Callable[[BinaryIO, str, str], Any], transport: Any = None,
         fail_status: bool = False, secret_headers: tuple[str, ...] = (),
         keep_secrets: Callable[[str], bool] | None = None, only_hosts: Callable[[str], bool] | None = None,
         verify: bool = True) -> Answer:
    """Send one request (one of json_body, content, data with or without files) and read its answer as `form`;
    `verify` False: the server's certificate is not checked (plan 80)."""
    scope = HttpGuard.from_hosts(allowed).scope()
    deadline = time.monotonic() + timeout
    try:
        with httpx.Client(transport=transport or PinnedTransport(scope, verify=verify), follow_redirects=False,
                          trust_env=False) as client:
            target = httpx.URL(checked_url(url))
            _own_host_only(headers, target)
            if params:  # after the URL's own query as typed (httpx would put `params` instead of it; M6)
                added = urlencode(params).encode("ascii")
                target = target.copy_with(query=target.query + b"&" + added if target.query else added)
            request = client.build_request(method, target, headers=headers,
                                           json=json_body, content=content, data=data, files=files,
                                           timeout=httpx.Timeout(timeout))
            rewind = (lambda: content.seek(0)) if content is not None and hasattr(content, "seek") else None
            response = _send(client, request, scope, rewind, secret_headers, keep_secrets, only_hosts)
            try:
                return _read(response, form if form in ANSWER_FORMS else "auto", to_file, deadline, timeout,
                             fail_status)
            finally:
                response.close()
    except httpx.TimeoutException:
        raise RequestFailed("timeout", seconds=timeout) from None
    except httpx.InvalidURL:
        raise RequestFailed("bad_url", url=url[:200]) from None
    except httpx.HTTPError as error:
        raise RequestFailed("failed", detail=f"{type(error).__name__}: {error}"[:300]) from None
    except Exception as error:  # noqa: BLE001 - h11's protocol errors and the like say "failed" (review M7)
        if type(error).__module__.startswith("flowyard"):  # the run's own: a file too large, the guard...
            raise
        raise RequestFailed("failed", detail=f"{type(error).__name__}: {error}"[:300]) from None
