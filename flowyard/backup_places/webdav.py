# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups in a folder of WebDAV (plan 77): ownCloud, OpenCloud, Nextcloud and any other; the folder's address (as the
service's WebDAV settings give it), a user and a password (an app password)."""
from __future__ import annotations

from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx

from . import Remote, ask, chunks, download, refused

LABEL = "WebDAV"
DAV = "{DAV:}"
MOST_LISTING = 10 * 1024 * 1024  # a folder's listing read at most
ASK = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/><d:getlastmodified/>'
       "</d:prop></d:propfind>")


class WebDav:
    label = LABEL

    def __init__(self, address: str, user: str, password: str) -> None:
        self.base = address if address.endswith("/") else address + "/"
        self.auth = (user, password)

    def _url(self, name: str) -> str:
        return self.base + quote(name)

    def _ask(self, method: str, url: str, **more) -> httpx.Response:
        return ask(LABEL, method, url, auth=self.auth, **more)

    def put(self, path: Path, name: str) -> None:
        self._ask("PUT", self._url(name), content=chunks(path),
                  headers={"Content-Length": str(path.stat().st_size), "Content-Type": "application/octet-stream"})

    def files(self) -> list[Remote]:
        answer = self._ask("PROPFIND", self.base, content=ASK.encode(),
                           headers={"Depth": "1", "Content-Type": "application/xml"})
        if len(answer.content) > MOST_LISTING:
            raise refused(LABEL, answer.status_code, "the listing is too long")
        own = unquote(urlsplit(self.base).path)
        found = []
        for response in ElementTree.fromstring(answer.content).iter(f"{DAV}response"):
            href = unquote(urlsplit(response.findtext(f"{DAV}href") or "").path)
            name = href[len(own):] if href.startswith(own) else href.rsplit("/", 1)[-1]
            if not name or "/" in name.strip("/"):
                continue  # the folder itself, or one inside it
            size = response.findtext(f".//{DAV}getcontentlength")
            stamp = response.findtext(f".//{DAV}getlastmodified")
            found.append(Remote(name.strip("/"), int(size) if size and size.isdigit() else 0,
                                parsedate_to_datetime(stamp) if stamp else None))
        return found

    def get(self, name: str, into: Path) -> None:
        download(LABEL, self._url(name), into, auth=self.auth)

    def delete(self, name: str) -> None:
        self._ask("DELETE", self._url(name))
