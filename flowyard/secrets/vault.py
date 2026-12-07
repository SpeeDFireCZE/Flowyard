# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of HashiCorp Vault (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2): a token or
AppRole (its token kept for most of its lease), a namespace, the KV version 2 mount; the secrets under the
paths of production and UAT (a secret is a path with data keys: a credential names one as `<path>#<key>`),
their keys from the values of their custom metadata. A credential's own secret is `<path>/<mark>` (the mark of
its placing) with its fields as its keys and `flowyard` (its keys) and `flowyard_own` (the mark) in its metadata,
the metadata written first (a refusal then leaves nothing unmarked; review of plan 24, I5)."""
from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import quote

from . import keys as secret_keys
from .base import (BAD_REF, GONE, MARK, NOT_OURS, READING_PRODUCTION, READING_UAT, SIGNING_IN, Secret, StoreFailed,
                   answered, call, failed, parts, step)

_TOKENS: dict[tuple[str, str, str, str], tuple[str, float]] = {}  # AppRole: (address, ns, role, secret) -> token
_LOCK = threading.Lock()
MAX_DEPTH, MAX_SECRETS = 8, 2000


class Vault:
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        self.name = name
        self.address = str(settings.get("address") or "").rstrip("/")
        self.namespace = str(settings.get("namespace") or "")
        self.mount = str(settings.get("mount") or "secret").strip("/")
        self.paths = {"production": str(settings.get("production_path") or "flowyard/production").strip("/"),
                      "uat": str(settings.get("uat_path") or "flowyard/uat").strip("/")}
        self.auth, self.role_id = settings.get("auth") or "token", str(settings.get("role_id") or "")
        self.secret = secret

    # --- signing in -------------------------------------------------------------------------------------

    def _headers(self, token: str | None = None) -> list[tuple[str, str]]:
        found = [("X-Vault-Namespace", self.namespace)] if self.namespace else []
        return found + ([("X-Vault-Token", token)] if token else [])

    def _token(self, again: bool = False) -> tuple[str, bool]:
        """(the token, whether it was just made): a token of the cache may have expired early; a new one may not."""
        if self.auth != "approle":
            return self.secret.get("token", ""), True
        key = (self.address, self.namespace, self.role_id, self.secret.get("secret_id", ""))
        with _LOCK:
            found = _TOKENS.get(key)
            if found and not again and found[1] > time.monotonic():
                return found[0], False
        answer = call(self.name, "POST", f"{self.address}/v1/auth/approle/login", headers=self._headers(),
                      json_body={"role_id": self.role_id, "secret_id": self.secret.get("secret_id", "")})
        auth = answer.body.get("auth") if isinstance(answer.body, dict) else None
        if answer.status != 200 or not isinstance(auth, dict) or not auth.get("client_token"):
            raise failed(self.name, answer)
        lease = auth.get("lease_duration") if isinstance(auth.get("lease_duration"), (int, float)) else 300
        with _LOCK:
            _TOKENS[key] = (auth["client_token"], time.monotonic() + max(1.0, lease * 0.8))
        return auth["client_token"], True

    def _ask(self, method: str, kind: str, path: str, *, list_: bool = False, body: Any = None) -> Any:
        url = f"{self.address}/v1/{quote(self.mount)}/{kind}/{quote(path)}"
        for again in (False, True):
            token, fresh = self._token(again)
            answer = call(self.name, method, url, params=[("list", "true")] if list_ else None, json_body=body,
                          headers=self._headers(token))
            if answer.status != 403 or fresh:  # a policy's 403 with a new token is no reason to sign in again
                return answer
        return answer

    # --- secrets ----------------------------------------------------------------------------------------

    def _path(self, environment: str, inner: str) -> str:
        try:
            return "/".join([self.paths[environment], *parts(inner)])
        except ValueError:
            raise StoreFailed(BAD_REF, secret=inner[:200], name=self.name) from None

    def _walk(self, environment: str) -> list[str]:
        """The secrets under the environment's path, as paths inside it."""
        found: list[str] = []
        waiting = [("", 0)]
        while waiting and len(found) < MAX_SECRETS:
            inner, depth = waiting.pop()
            body = answered(self.name, self._ask("GET", "metadata", "/".join(
                part for part in (self.paths[environment], inner) if part), list_=True))
            if body is None:
                continue
            for key in (body.get("data") or {}).get("keys") or []:
                below = f"{inner}/{key}".strip("/") if inner else str(key).strip("/")
                if str(key).endswith("/"):
                    if depth < MAX_DEPTH:
                        waiting.append((below, depth + 1))
                else:
                    found.append(below)
        return sorted(found)

    def _metadata(self, path: str) -> dict[str, str] | None:
        body = answered(self.name, self._ask("GET", "metadata", path))
        if body is None:
            return None
        return {str(key): str(value) for key, value in ((body.get("data") or {}).get("custom_metadata") or {}).items()}

    def _data(self, path: str) -> dict[str, Any] | None:
        body = answered(self.name, self._ask("GET", "data", path))
        if body is None:
            return None
        return ((body.get("data") or {}).get("data")) or {}

    @staticmethod
    def _keys(metadata: dict[str, str]) -> frozenset[str]:
        return frozenset(secret_keys.found_in(" ".join(metadata.values())))

    @staticmethod
    def _own(metadata: dict[str, str] | None) -> str | None:
        own = (metadata or {}).get("flowyard_own", "")
        return own if MARK.fullmatch(own) else None

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        """The secrets under the environment's path, a key of their data each; with `wanted`, only the data of
        those that carry one of these keys is read (review of plan 24, minor 8)."""
        found = []
        for inner in self._walk(environment):
            path = self._path(environment, inner)
            metadata = self._metadata(path) or {}
            carried = self._keys(metadata)
            if wanted is not None and not carried & wanted:
                continue
            data = self._data(path) or {}
            found += [Secret(f"{inner}#{key}", carried, self._own(metadata)) for key in data]
        return sorted(found, key=lambda one: one.ref)

    def read(self, environment: str, ref: str) -> tuple[str, frozenset[str]]:
        inner, _, key = ref.rpartition("#")
        path = self._path(environment, inner)
        data = self._data(path)
        if data is None or key not in data:
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        return str(data[key]), self._keys(self._metadata(path) or {})

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        """The credential's own secret made exactly `values` (field -> how it names them; its path is the mark of
        its placing, so `existing` changes nothing here); never over a secret Flowyard did not make for it. The
        metadata first: a refused write of the data then deletes what is new (nothing unmarked or half left)."""
        path = self._path(environment, mark)
        metadata = self._metadata(path)
        if metadata is not None and self._own(metadata) != mark:
            raise StoreFailed(NOT_OURS, secret=path, name=self.name)
        answer = self._ask("POST", "metadata", path, body={"custom_metadata": {"flowyard": " ".join(sorted(keys)),
                                                                                 "flowyard_own": mark}})
        if answer.status not in (200, 204):
            raise failed(self.name, answer)
        answer = self._ask("POST", "data", path, body={"data": values})
        if answer.status not in (200, 204):
            if metadata is None:  # it was new: none of it stays
                self._ask("DELETE", "metadata", path)
            raise failed(self.name, answer)
        return {field: f"{mark}#{field}" for field in values}

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        path = self._path(environment, mark)
        if self._own(self._metadata(path)) == mark:
            answer = self._ask("POST", "metadata", path, body={"custom_metadata": {
                "flowyard": " ".join(sorted(keys)), "flowyard_own": mark}})
            if answer.status not in (200, 204):
                raise failed(self.name, answer)

    def delete_own(self, environment: str, mark: str) -> None:
        path = self._path(environment, mark)
        if self._own(self._metadata(path)) == mark:
            answer = self._ask("DELETE", "metadata", path)
            if answer.status not in (200, 204, 404):
                raise failed(self.name, answer)

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in (("production", READING_PRODUCTION), ("uat", READING_UAT)):
            with step(key, where=f"{self.mount}/{self.paths[environment]}"):
                self._walk(environment)
