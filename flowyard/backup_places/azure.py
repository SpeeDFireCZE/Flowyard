# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups in a container of Azure Blob (plan 77), under a prefix: by the storage account's key (Shared Key) or a SAS
token of the container (read, write, list, delete); the endpoint for another cloud or Azurite (empty: the account's
address at core.windows.net). One request a backup, so 5000 MiB at most."""
from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from ..i18n_keys import N_
from . import MOST_PAGES, PlaceFailed, Remote, ask, chunks, download, listed, readable, refused

LABEL = "Azure Blob"
VERSION = "2021-08-06"
MOST = 5000 * 1024**2  # bytes a Put Blob takes
TOO_LARGE = N_("Azure takes one backup of at most 5000 MiB in one go: this one is larger.")
SIGNED = ("content-encoding", "content-language", "content-length", "content-md5", "content-type", "date",
          "if-modified-since", "if-match", "if-none-match", "if-unmodified-since", "range")


def shared_key(account: str, key: str, method: str, path_and_query: str, headers: dict[str, str]) -> str:
    """The Authorization of Shared Key for a request: its method, its path and query as sent, its headers (names in
    lower case)."""
    parts = urlsplit(path_and_query)
    given = {name: ("" if name == "content-length" and headers.get(name) == "0" else headers.get(name, ""))
             for name in SIGNED}
    own = "".join(f"{name}:{headers[name].strip()}\n" for name in sorted(headers) if name.startswith("x-ms-"))
    query = "".join(f"\n{name.lower()}:{','.join(sorted(values))}"
                    for name, values in sorted(parse_qs(parts.query, keep_blank_values=True).items()))
    to_sign = "\n".join([method, *given.values(), own + f"/{account}{parts.path}{query}"])
    signature = base64.b64encode(hmac.new(base64.b64decode(key), to_sign.encode(), hashlib.sha256).digest()).decode()
    return f"SharedKey {account}:{signature}"


class Azure:
    label = LABEL

    def __init__(self, account: str, container: str, prefix: str, *, key: str = "", sas: str = "",
                 endpoint: str = "") -> None:
        self.account, self.container, self.key, self.sas = account, container, key, sas.lstrip("?")
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        base = urlsplit(endpoint if endpoint else f"https://{account}.blob.core.windows.net")
        self.origin, self.root = f"{base.scheme}://{base.netloc}", base.path.rstrip("/")

    def _target(self, name: str | None, query: dict[str, str]) -> tuple[str, str]:
        path = f"{self.root}/{quote(self.container)}" + (f"/{quote(self.prefix + name)}" if name is not None else "")
        return path, urlencode(sorted(query.items()))

    def _headers(self, method: str, path: str, query: str, more: dict[str, str]) -> dict[str, str]:
        headers = {"x-ms-date": format_datetime(datetime.now(UTC), usegmt=True), "x-ms-version": VERSION, **more}
        if self.key:
            headers["authorization"] = shared_key(self.account, self.key, method, f"{path}?{query}" if query else path,
                                                  {name.lower(): value for name, value in headers.items()})
        return headers

    def _url(self, path: str, query: str) -> str:
        whole = "&".join(one for one in (query, "" if self.key else self.sas) if one)
        return f"{self.origin}{path}" + (f"?{whole}" if whole else "")

    def _ask(self, method: str, name: str | None, query: dict[str, str] | None = None,
             headers: dict[str, str] | None = None, **more) -> httpx.Response:
        path, text = self._target(name, query or {})
        return ask(LABEL, method, self._url(path, text), headers=self._headers(method, path, text, headers or {}),
                   **more)

    def put(self, path: Path, name: str) -> None:
        size = path.stat().st_size
        if size > MOST:
            raise PlaceFailed(TOO_LARGE)
        self._ask("PUT", name, headers={"x-ms-blob-type": "BlockBlob", "Content-Length": str(size),
                                        "Content-Type": "application/octet-stream"}, content=chunks(path))

    @readable(LABEL)
    def files(self) -> list[Remote]:
        found, marker = [], ""
        for _page in range(MOST_PAGES):
            query = {"restype": "container", "comp": "list", "prefix": self.prefix,
                     **({"marker": marker} if marker else {})}
            tree = listed(LABEL, self._ask("GET", None, query).content)
            for blob in tree.iter("Blob"):
                name = (blob.findtext("Name") or "")[len(self.prefix):]
                if name and "/" not in name:
                    stamp = blob.findtext("Properties/Last-Modified")
                    found.append(Remote(name, int(blob.findtext("Properties/Content-Length") or 0),
                                        parsedate_to_datetime(stamp) if stamp else None))
            marker = tree.findtext("NextMarker") or ""
            if not marker:
                return found
        raise refused(LABEL, 200, "the listing does not end")

    def get(self, name: str, into: Path) -> None:
        path, query = self._target(name, {})
        download(LABEL, self._url(path, query), into, headers=self._headers("GET", path, query, {}))

    def delete(self, name: str) -> None:
        self._ask("DELETE", name)
