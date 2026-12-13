# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backups in a bucket of S3 (plan 77): Amazon's (no endpoint: the region's own address) or a compatible one (MinIO,
Wasabi, Ceph… by its endpoint; path-style addresses for those that want them, as MinIO), under a prefix. Signature
Version 4 (secrets/aws.sign), the body unsigned so a backup streams; one request a backup, so 5 GB at most."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from ..i18n_keys import N_
from ..secrets import aws
from . import MOST_PAGES, PlaceFailed, Remote, ask, chunks, download, listed, readable, refused

LABEL = "S3"
MOST = 5 * 1024**3  # bytes S3 takes in one PUT
TOO_LARGE = N_("S3 takes one backup of at most 5 GB in one go: this one is larger.")
XMLNS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"  # the hash of nothing


class S3:
    label = LABEL

    def __init__(self, endpoint: str, region: str, bucket: str, prefix: str, access_key: str, secret_key: str, *,
                 path_style: bool = False) -> None:
        self.region, self.bucket, self.access, self.secret = region or "us-east-1", bucket, access_key, secret_key
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        if endpoint:
            parts = urlsplit(endpoint if "://" in endpoint else f"https://{endpoint}")
            self.scheme, host = parts.scheme, parts.netloc
        else:
            self.scheme, host = "https", f"s3.{self.region}.amazonaws.com"
        self.host, self.root = (host, f"/{bucket}") if path_style else (f"{bucket}.{host}", "")

    def _path(self, key: str = "") -> str:
        return quote(f"{self.root}/{key}", safe="/-_.~")

    def _headers(self, method: str, path: str, query: str, payload: str) -> dict[str, str]:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        signed = {"host": self.host, "x-amz-content-sha256": payload, "x-amz-date": stamp}
        return {**signed, "authorization": aws.sign(method, self.host, path, query, signed, b"", region=self.region,
                                                    service="s3", access_key=self.access, secret_key=self.secret,
                                                    amz_date=stamp, payload_hash=payload)}

    def _ask(self, method: str, key: str = "", query: str = "", **more) -> httpx.Response:
        path = self._path(key)
        headers = {**self._headers(method, path, query, more.pop("payload", EMPTY)), **more.pop("headers", {})}
        url = f"{self.scheme}://{self.host}{path}" + (f"?{query}" if query else "")
        return ask(LABEL, method, url, headers=headers, **more)

    def put(self, path: Path, name: str) -> None:
        size = path.stat().st_size
        if size > MOST:
            raise PlaceFailed(TOO_LARGE)
        self._ask("PUT", self.prefix + name, content=chunks(path), payload="UNSIGNED-PAYLOAD",
                  headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"})

    @readable(LABEL)
    def files(self) -> list[Remote]:
        found, token = [], None
        for _page in range(MOST_PAGES):
            pairs = {"list-type": "2", "prefix": self.prefix, **({"continuation-token": token} if token else {})}
            query = "&".join(f"{quote(name, safe='')}={quote(value, safe='')}" for name, value in sorted(pairs.items()))
            tree = listed(LABEL, self._ask("GET", "", query).content)
            for one in tree.iter(f"{XMLNS}Contents"):
                key = one.findtext(f"{XMLNS}Key") or ""
                name = key[len(self.prefix):]
                if name and "/" not in name:
                    stamp = one.findtext(f"{XMLNS}LastModified")
                    found.append(Remote(name, int(one.findtext(f"{XMLNS}Size") or 0),
                                        datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None))
            token = tree.findtext(f"{XMLNS}NextContinuationToken")
            if (tree.findtext(f"{XMLNS}IsTruncated") or "").lower() != "true" or not token:
                return found
        raise refused(LABEL, 200, "the listing does not end")

    def get(self, name: str, into: Path) -> None:
        path = self._path(self.prefix + name)
        download(LABEL, f"{self.scheme}://{self.host}{path}", into, headers=self._headers("GET", path, "", EMPTY))

    def delete(self, name: str) -> None:
        self._ask("DELETE", self.prefix + name)
