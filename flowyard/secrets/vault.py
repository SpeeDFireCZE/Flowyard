# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of HashiCorp Vault (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2): a token or
AppRole (its token kept for most of its lease), a namespace, the KV version 2 mount; the secrets under the
paths of production and UAT (a secret is a path with data keys: a credential names one as `<path>#<key>`),
their keys from the values of their custom metadata. A credential's own secret is `<path>/<mark>` (the mark of
its placing) with its fields as its keys and `flowyard` (its keys) and `flowyard_own` (the mark) in its metadata,
the metadata written first (a refusal then leaves nothing unmarked; review of plan 24, I5).

A token of one's own ends, a usual one after 32 days: keep_alive() renews it for as long as Vault lets it."""
from __future__ import annotations

import contextlib
from typing import Any
from urllib.parse import quote

from . import keys as secret_keys
from .base import BAD_REF, GONE, NOT_OURS, READING, SIGNING_IN, Client, Secret, StoreFailed, own_in, parts, step

MAX_DEPTH, MAX_SECRETS = 8, 2000


class Vault(Client):
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        super().__init__(name, secret)
        self.address = str(settings.get("address") or "").rstrip("/")
        self.namespace = str(settings.get("namespace") or "")
        self.mount = str(settings.get("mount") or "secret").strip("/")
        self.paths = {"production": str(settings.get("production_path") or "flowyard/production").strip("/"),
                      "uat": str(settings.get("uat_path") or "flowyard/uat").strip("/")}
        self.auth, self.role_id = settings.get("auth") or "token", str(settings.get("role_id") or "")
        self.renews = self.auth != "approle"
        self.account = (self.address, self.namespace, self.role_id, secret.get("secret_id", ""))

    # --- signing in -------------------------------------------------------------------------------------

    def _headers(self, token: str | None = None) -> list[tuple[str, str]]:
        found = [("X-Vault-Namespace", self.namespace)] if self.namespace else []
        return found + ([("X-Vault-Token", token)] if token else [])

    def _token(self, again: bool = False) -> tuple[str, bool]:
        """One of one's own is there; AppRole signs in for one."""
        return (self.secret.get("token", ""), True) if self.renews else super()._token(again)

    def _sign_in(self) -> tuple[str, Any]:
        answer = self._call("POST", f"{self.address}/v1/auth/approle/login", headers=self._headers(),
                            json_body={"role_id": self.role_id, "secret_id": self.secret.get("secret_id", "")})
        auth = answer.fields.get("auth")
        if answer.status != 200 or not isinstance(auth, dict) or not auth.get("client_token"):
            raise self._refused(answer) if answer.status < 500 else self._failed(answer)  # Vault says it with a 400
        return auth["client_token"], auth.get("lease_duration")

    def _reads(self) -> bool:
        """Whether the token opens one of the two places; that there is nothing is an answer too."""
        for path in self.paths.values():
            for place, params in ((path, [("list", "true")]), (f"{path}/flowyard", None)):
                answer = self._call("GET", f"{self.address}/v1/{quote(self.mount)}/metadata/{quote(place)}", params=params,
                                    headers=self._headers(self._token()[0]))
                if answer.status in (200, 404):
                    return True
        return False

    def _own_token(self, action: str, method: str = "GET") -> Any:
        """What Vault says of the token of one's own; {} for one that may not ask that (made without the policy `default`)
        and still reads; StoreFailed when Vault takes it no more."""
        answer = self._call(method, f"{self.address}/v1/auth/token/{action}", headers=self._headers(self._token()[0]))
        if answer.status in (400, 403):
            if self._reads():
                return {}
            raise self._refused(answer)
        return self._answered(answer, missing=())

    def keep_alive(self) -> float | None:
        """A token of one's own renewed once a third of its time is gone; the seconds it has left, None for one that
        does not end (and for AppRole, which gets a new one)."""
        if not self.renews:
            return None
        found = self._own_token("lookup-self").get("data") or {}
        left, whole = found.get("ttl"), found.get("creation_ttl")
        if not isinstance(left, (int, float)) or not left:
            return None
        if found.get("renewable") and (not isinstance(whole, (int, float)) or left < whole * 2 / 3):
            with contextlib.suppress(StoreFailed):  # it may not renew itself: it lives as long as it has left
                renewed = (self._own_token("renew-self", "POST").get("auth") or {}).get("lease_duration")
                left = renewed if isinstance(renewed, (int, float)) and renewed else left
        return float(left)

    def _ask(self, method: str, kind: str, path: str, *, list_: bool = False, body: Any = None,
             hide: Any = ()) -> Any:
        url = f"{self.address}/v1/{quote(self.mount)}/{kind}/{quote(path)}"
        params = [("list", "true")] if list_ else None
        answer = self._with_token(403, lambda token: self._call(method, url, params=params, json_body=body, hide=hide,
                                                                headers=self._headers(token)))
        if answer.status == 403 and self.renews:  # Vault says the same of a token that ended: ask of it
            self._once("the token lives", lambda: self._own_token("lookup-self"))
        return answer

    # --- secrets ----------------------------------------------------------------------------------------

    def _path(self, environment: str, inner: str) -> str:
        try:
            return "/".join([self.paths[environment], *parts(inner)])
        except ValueError:
            raise StoreFailed(BAD_REF, secret=inner[:200], name=self.name) from None

    def _folder(self, environment: str, inner: str) -> list[str]:
        """What is right under a path inside the environment's; a folder ends with a slash."""
        path = "/".join(part for part in (self.paths[environment], inner) if part)
        body = self._answered(self._ask("GET", "metadata", path, list_=True)) or {}
        return [str(key) for key in (body.get("data") or {}).get("keys") or []]

    def _walk(self, environment: str) -> list[str]:
        """The secrets under the environment's path, as paths inside it; a folder below that may not be read is passed
        over."""
        found: list[str] = []
        waiting = [("", 0)]
        while waiting and len(found) < MAX_SECRETS:
            inner, depth = waiting.pop()
            try:
                keys = self._folder(environment, inner)
            except StoreFailed as failed:
                if not (inner and failed.denied):
                    raise
                continue
            for key in keys:
                below = f"{inner}/{key}".strip("/")
                if not key.endswith("/"):
                    found.append(below)
                elif depth < MAX_DEPTH:
                    waiting.append((below, depth + 1))
        self.cut = self.cut or bool(waiting) or len(found) > MAX_SECRETS
        return sorted(found)[:MAX_SECRETS]

    def _metadata(self, path: str) -> dict[str, str] | None:
        body = self._answered(self._ask("GET", "metadata", path))
        if body is None:
            return None
        return {str(key): str(value) for key, value in ((body.get("data") or {}).get("custom_metadata") or {}).items()}

    def _data(self, path: str) -> dict[str, Any] | None:
        body = self._answered(self._ask("GET", "data", path))
        if body is None:
            return None
        return ((body.get("data") or {}).get("data")) or {}

    @staticmethod
    def _keys(metadata: dict[str, str]) -> frozenset[str]:
        return secret_keys.found_in(" ".join(metadata.values()))

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        """The secrets under the environment's path, a key of their data each; with `wanted`, only the data of
        those that carry one of these keys is read (review of plan 24, minor 8)."""
        def look(inner: str) -> list[Secret]:
            path = self._path(environment, inner)
            metadata = self._metadata(path) or {}
            carried = self._keys(metadata)
            if wanted is not None and not carried & wanted:
                return []
            return [Secret(f"{inner}#{key}", carried, own_in(metadata)) for key in self._data(path) or {}
                    if "#" not in key]

        return self._offered(self._walk(environment), look)

    def read(self, environment: str, ref: str) -> Secret:
        inner, _, key = ref.rpartition("#")
        path = self._path(environment, inner)
        data = self._once(path, lambda: self._data(path))
        if data is None or key not in data:
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        metadata = self._once((path, "metadata"), lambda: self._metadata(path) or {})
        return Secret(ref, self._keys(metadata), own_in(metadata), str(data[key]))

    def holds(self, environment: str, mark: str) -> bool:
        return own_in(self._metadata(self._path(environment, mark))) == mark

    def _mark(self, path: str, mark: str, keys: set[str]) -> None:
        answer = self._ask("POST", "metadata", path, body={"custom_metadata": {"flowyard": " ".join(sorted(keys)),
                                                                               "flowyard_own": mark}})
        if answer.status not in (200, 204):
            raise self._failed(answer)

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        """The credential's own secret made exactly `values` (field -> how it names them; its path is the mark of
        its placing, so `existing` changes nothing here); never over a secret Flowyard did not make for it. The
        metadata first: a refused write of the data then deletes what is new (nothing unmarked or half left)."""
        self._seen.clear()
        path = self._path(environment, mark)
        metadata = self._metadata(path)
        if metadata is not None and own_in(metadata) != mark:
            raise StoreFailed(NOT_OURS, secret=path, name=self.name)
        self._mark(path, mark, keys)
        answer = self._ask("POST", "data", path, body={"data": values}, hide=values.values())
        if answer.status not in (200, 204):
            if metadata is None:  # it was new: none of it stays
                self._ask("DELETE", "metadata", path)
            raise self._failed(answer)
        return {field: f"{mark}#{field}" for field in values}

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        if self.holds(environment, mark):
            self._mark(self._path(environment, mark), mark, keys)

    def delete_own(self, environment: str, mark: str) -> None:
        self._seen.clear()
        if self.holds(environment, mark):
            answer = self._ask("DELETE", "metadata", self._path(environment, mark))
            if answer.status not in (200, 204, 404):
                raise self._failed(answer)

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in READING:
            with step(key, where=f"{self.mount}/{self.paths[environment]}"):
                self._folder(environment, "")
