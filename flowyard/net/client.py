# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one HTTP client of runs (design of runs, B6, B12): every target and every redirect passes the
SSRF guard first and the connection goes to the address it approved (guard.py). An answer becomes
data (JSON), text, or a file streamed to the run's file store; an answer that is no file is read
into memory up to MAX_ANSWER_BYTES. Failures are RequestFailed with a kind MESSAGES says in words: whole, so whoever says
them hides the secrets of the call first and cuts them after (credentials.runtime.request_failed)."""
# The sending and reading are adapted from Flowyard's prototype (same author); files and the choice of the answer's form
# are new.
from __future__ import annotations

import contextlib
import dataclasses
import email.message
import math
import re
import zlib
from collections.abc import Callable, Iterator
from typing import Any, BinaryIO
from urllib.parse import urlencode

import httpx

from .. import charsets, strict_json
from ..i18n_keys import N_
from ..streams import Pieces
from .guard import DEFAULT_PORTS, BlockedTarget, GuardScope, PinnedTransport
from .held import Held

MESSAGES = {"bad_url": N_("The URL must start with http:// or https:// and name a host: {url}"),
            "bad_header": N_("The header {header} holds what no header can carry: a line break, or letters with accents."),
            "blocked": N_("This address may not be called: {refused_said}"),
            "timeout": N_("The request took longer than {seconds} s."),
            "failed": N_("The request failed: {detail}"),
            "too_big": N_("The answer is larger than {mb} MB; ask for it as a file."),
            "packed": N_("The answer is packed more than once ({codings}): it is not unpacked."),
            "redirects": N_("Too many redirects (more than {count})."), "not_json": N_("The answer is no JSON."),
            "not_listed": N_("The call was sent on to {address}, where its secret may not go: it stopped there."),
            "moved": N_("The server sends the call on to {address}: enter that address.")}
MAX_ANSWER_BYTES = 10 * 2**20
MAX_ERROR_BYTES = 2**16  # of an answer that fails the item: a little to say
MAX_REDIRECTS = 5
ANSWER_FORMS = ("auto", "json", "text", "file")
TEXT_TYPES = re.compile(r"^(text/|application/(xml|javascript|x-www-form-urlencoded)$|.+\+xml$)")
JSON_TYPES = re.compile(r"^(application|text)/(x-)?(json|.+\+json)$")
ZIPPED = ("gzip", "x-gzip", "deflate")  # the codings of an answer that are unpacked here
AT_ONCE = 2**20  # unpacked bytes held before their count is looked at
MOST_DISPOSITION = 10_000  # characters of the header that names a file: its parser takes time by the square of them


class RequestFailed(Exception):
    """kind: one of MESSAGES; values fill its sentence."""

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
    is_text: bool = False  # the body is a text the server sent as one, no JSON

    @property
    def fields(self) -> dict[str, Any]:
        """The body when it is a JSON object, an empty one for anything else (a list, a page of a proxy)."""
        return self.body if isinstance(self.body, dict) else {}


def as_sent(url: str) -> str:
    """The URL as httpx sends it (dot segments removed, what needs it quoted): a signature over it holds (Akamai's
    EdgeGrid; review of plan 37). RequestFailed(bad_url) for one that is none."""
    return str(httpx.URL(checked_url(url)))


def checked_url(url: Any) -> str:
    """The URL of a request: http(s) with a host and no spaces, else RequestFailed(bad_url)."""
    if not isinstance(url, str) or not url.strip().lower().startswith(("http://", "https://")) \
            or any(char.isspace() for char in url.strip()):
        raise RequestFailed("bad_url", url=str(url))
    try:
        if not httpx.URL(url.strip()).host:
            raise RequestFailed("bad_url", url=url)
    except httpx.InvalidURL:
        raise RequestFailed("bad_url", url=url) from None
    return url.strip()


def _checked_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The headers without the white space around their values, which is no part of them: a token read from a file ends
    with a line break. One no header can carry is refused by its name alone: the library's own error quotes its value,
    a credential's too, in a form nobody looks for (audit of 24. 12. 2026)."""
    found = [(name, str(value).strip(" \t\r\n\v\f")) for name, value in headers]
    for name, value in found:
        if not value.isascii() or any(sign in value for sign in "\0\r\n\v\f"):
            raise RequestFailed("bad_header", header=name)
    return found


HOST_HEADER = N_("The Host header is taken from the address and cannot name another host.")


def _own_host_only(headers: list[tuple[str, str]], target: httpx.URL) -> None:
    """A Host header may only say what the address says (security audit of 12. 12.): where a call may go, and where a
    credential may go, is checked on the address, and a server behind it routes by Host. The same server however it
    is written: with its port (the address's, or the scheme's own), an international name either way."""
    default = DEFAULT_PORTS.get(target.scheme)
    for name, value in headers:
        if str(name).strip().lower() != "host":
            continue
        try:
            said = httpx.URL(f"{target.scheme}://{str(value).strip()}")
            same = said.raw_host.lower() == target.raw_host.lower() and bool(said.raw_host) \
                and (said.port or default) == (target.port or default) \
                and not said.userinfo and said.raw_path in (b"", b"/")
        except (httpx.InvalidURL, ValueError):
            same = False
        if not same:
            raise RequestFailed("blocked", refused_said=HOST_HEADER)


def _body(response: httpx.Response) -> Iterator[bytes]:
    """The bytes of an answer as they come, unpacked at most AT_ONCE at a time. The library unpacks every coding an answer
    names, each piece whole: 2 KB packed by gzip twice were 2 GB of memory before anybody asked their count (audit of 24.
    12. 2026). A coding it does not know is left as it came, here too."""
    named = [one.strip().lower() for one in response.headers.get("content-encoding", "").split(",")]
    packed = [one for one in named if one in ZIPPED]
    if len(packed) > 1:
        raise RequestFailed("packed", codings=", ".join(packed[:5]))
    return _unzipped(response.iter_raw(), raw_too=packed == ["deflate"]) if packed else response.iter_raw()


def _unzipped(pieces: Iterator[bytes], *, raw_too: bool) -> Iterator[bytes]:
    """`raw_too`: some servers send deflate without the two bytes it starts with."""
    unpack = zlib.decompressobj(zlib.MAX_WBITS | 32)  # with the head of gzip or of zlib
    for piece in pieces:
        more = True
        while more:
            try:
                made = unpack.decompress(piece, AT_ONCE)
            except zlib.error as error:
                if not raw_too:
                    raise httpx.DecodingError(str(error)) from None
                unpack, raw_too = zlib.decompressobj(-zlib.MAX_WBITS), False
                continue
            raw_too = False
            if made:
                yield made
            if unpack.eof:
                return
            piece = unpack.unconsumed_tail
            more = bool(piece) or len(made) == AT_ONCE


def _loses_tls(first: httpx.URL, url: httpx.URL) -> bool:
    return first.scheme == "https" and url.scheme != "https"


def _cookies(typed: str, since: str | None) -> str:
    """A Cookie header typed by hand with what the server's answers have set `since`, which wins for the same name."""
    new = [one.strip() for one in (since or "").split(";") if one.strip()]
    names = {one.partition("=")[0] for one in new}
    return "; ".join([one.strip() for one in typed.split(";") if one.strip().partition("=")[0] not in names] + new)


def _send(client: httpx.Client, request: httpx.Request, scope: GuardScope, rewind: Callable[[], None] | None,
          secret_headers: tuple[str, ...], keep_secrets: Callable[[str], bool] | None,
          only_hosts: Callable[[str], bool] | None, secret_body: bool, follow: bool) -> httpx.Response:
    first = request.url
    for hop in range(MAX_REDIRECTS + 1):
        if hop and rewind is not None:
            rewind()  # a 307/308 sends the body again: a file from its start (review of plan 12, M7)
        if hop and (keep_secrets is None or not keep_secrets(request.url.host) or _loses_tls(first, request.url)):
            for name in secret_headers:  # a credential's values never follow to a host they may not go to, nor in clear
                request.headers.pop(name, None)
        try:
            scope.check_url(request.url)
        except BlockedTarget as blocked:
            raise RequestFailed("blocked", **blocked.said()) from None
        # every hop (a custom step's list, plan 59); what holds {{ secret }} never in clear once it was not
        if (only_hosts is not None and not only_hosts(request.url.host)) or (secret_body and _loses_tls(first, request.url)):
            raise RequestFailed("not_listed", host=request.url.host, address=f"{request.url.scheme}://{request.url.host}")
        response = client.send(request, stream=True, follow_redirects=False)
        if response.next_request is None:
            return response
        response.close()
        sent, request = request, response.next_request
        same_server = (sent.url.scheme, sent.url.host, sent.url.port) == (request.url.scheme, request.url.host, request.url.port)
        if same_server and "cookie" in sent.headers:  # the library drops a typed one at every redirect, "/a" to "/a/" too
            request.headers["cookie"] = _cookies(sent.headers["cookie"], request.headers.get("cookie"))
        if not follow:
            raise RequestFailed("moved", address=f"{request.url.scheme}://{request.url.netloc.decode('ascii')}")
    raise RequestFailed("redirects", count=MAX_REDIRECTS)


def _headers(response: httpx.Response) -> dict[str, str]:
    """By their names in small letters; without a session somebody else's server gave: never into the data of a run."""
    return {name: value for name, value in response.headers.items() if name != "set-cookie"}


def _file_name(response: httpx.Response) -> str:
    """The name the server gives the file: filename* (how a name with accents is sent) before the plain filename some
    send beside it; else the end of the address."""
    said = email.message.Message()
    # "attachment, filename=…", as some scripts write it
    said["content-disposition"] = re.sub(r"^\s*(\w+)\s*,", r"\1;", response.headers.get("content-disposition", "")[:MOST_DISPOSITION])
    names = [value for name, value in said.get_params([], "content-disposition") if name == "filename"]
    name = next((one for one in names if isinstance(one, tuple)), names[0] if names else "")
    if isinstance(name, tuple):  # (encoding, language, its bytes as Latin-1)
        name = _decoded(name[2].encode("latin-1", "replace"), name[0])
    return name.strip() or response.url.path.rstrip("/").rsplit("/", 1)[-1] or "download"


def _decoded(raw: bytes, encoding: str | None) -> str:
    return raw.decode(charsets.of_text(encoding or "utf-8") or "utf-8", errors="replace")


def _json(raw: bytes, response: httpx.Response) -> Any:
    """The answer's data: UTF, as JSON is sent, or the encoding an older server names (windows-1250)."""
    try:
        return strict_json.loads(raw, odd_numbers=True) if raw else None
    except ValueError:
        if not response.charset_encoding:
            raise
        return strict_json.loads(_decoded(raw, response.charset_encoding), odd_numbers=True)


def _read(response: httpx.Response, form: str, to_file: Callable[[BinaryIO, str, str], Any] | None,
          fail_status: bool) -> Answer:
    kind = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    status, headers = response.status_code, _headers(response)
    chunks = _body(response)
    if fail_status and status >= 400:  # the item fails: no file kept for it, only a little to say
        raw = b""
        for chunk in chunks:
            raw += chunk
            if len(raw) >= MAX_ERROR_BYTES:
                break
        return Answer(status, headers, _decoded(raw[:MAX_ERROR_BYTES], response.charset_encoding))
    if to_file is not None and response.request.method != "HEAD" and (
            form == "file" or (form == "auto" and kind and not JSON_TYPES.match(kind) and not TEXT_TYPES.match(kind))):
        if response.headers.get("content-encoding", "").strip().lower() == "x-gzip":  # so Apache says of a .gz file: it is one
            chunks = response.iter_raw()
        return Answer(status, headers, None,
                      to_file(Pieces(chunks), _file_name(response), kind or "application/octet-stream"))
    content, size = [], 0
    for chunk in chunks:
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            raise RequestFailed("too_big", mb=MAX_ANSWER_BYTES // 2**20)
        content.append(chunk)
    raw = b"".join(content)
    if form == "json" or (form != "text" and (not kind or JSON_TYPES.match(kind))):
        try:
            return Answer(status, headers, _json(raw, response))
        except ValueError:
            if form == "json" and status < 400:  # a refusal comes as a page or a plain text: it is its answer
                raise RequestFailed("not_json") from None
    return Answer(status, headers, _decoded(raw, response.charset_encoding), is_text=True)


def _too_long(seconds: float) -> RequestFailed:
    return RequestFailed("timeout", seconds=f"{round(seconds, 1):g}")  # never 2.999217076227069


def send(method: str, url: str, *, params: list[tuple[str, str]], headers: list[tuple[str, str]],
         json_body: Any = None, content: BinaryIO | None = None, data: dict[str, str] | None = None,
         files: dict[str, tuple[str, BinaryIO, str]] | None = None, timeout: float, allowed: list[str],
         form: str = "auto", to_file: Callable[[BinaryIO, str, str], Any] | None = None, transport: Any = None,
         fail_status: bool = False, secret_headers: tuple[str, ...] = (),
         keep_secrets: Callable[[str], bool] | None = None, only_hosts: Callable[[str], bool] | None = None,
         secret_body: bool = False, verify: bool = True, follow: bool = True,
         stopped: Callable[[], bool] | None = None) -> Answer:
    """Send one request (one of json_body, content, data with or without files) and read its answer as `form`, all of it
    within `timeout` seconds (a large body as long as each piece of it goes) and only until `stopped` says so (the end of
    its run, Cancel): a file is given to `to_file`, without it every answer is data. The names in `secret_headers` go on
    to a redirect's host only when `keep_secrets` takes it, the whole call only when `only_hosts` does; neither they nor,
    with `secret_body`, the call go on from https to http. `verify` False: the server's certificate is not checked (plan
    80); `follow` False: a redirect is a failure, for a call whose body is a secret (it goes along with a 307 to any host;
    audit of 24. 12. 2026)."""
    scope = GuardScope(allowed)
    try:
        with (Held(math.inf, stopped) if stopped else contextlib.nullcontext()) as held, \
                httpx.Client(transport=transport or PinnedTransport(scope, verify=verify, seconds=timeout, held=held),
                             follow_redirects=False, trust_env=False,
                             headers={"accept-encoding": "gzip, deflate"}) as client:  # what _body unpacks
            target, headers = httpx.URL(checked_url(url)), _checked_headers(headers)
            _own_host_only(headers, target)
            if params:  # after the URL's own query as typed (httpx would put `params` instead of it; M6)
                added = urlencode(params).encode("ascii")
                target = target.copy_with(query=target.query + b"&" + added if target.query else added)
            request = client.build_request(method, target, headers=headers,
                                           json=json_body, content=content, data=data, files=files,
                                           timeout=httpx.Timeout(timeout))
            rewind = (lambda: content.seek(0)) if hasattr(content, "seek") else None
            response = _send(client, request, scope, rewind, secret_headers, keep_secrets, only_hosts, secret_body, follow)
            try:
                return _read(response, form if form in ANSWER_FORMS else "auto", to_file, fail_status)
            finally:
                response.close()
    except httpx.TimeoutException:
        raise _too_long(timeout) from None
    except httpx.InvalidURL:
        raise RequestFailed("bad_url", url=url) from None
    except httpx.HTTPError as error:
        if stopped is not None and stopped():  # its connection was cut: whatever the library says of it, this is why
            raise _too_long(timeout) from None
        raise RequestFailed("failed", detail=f"{type(error).__name__}: {error}") from None
    except Exception as error:  # noqa: BLE001 - h11's protocol errors and the like say "failed" (review M7)
        if type(error).__module__.startswith("flowyard"):  # the run's own: a file too large, the guard...
            raise
        raise RequestFailed("failed", detail=f"{type(error).__name__}: {error}") from None
