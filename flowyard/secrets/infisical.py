# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of Infisical (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2), its API v4:
Universal Auth (the access token kept until shortly before it expires, signed in again on a 401), the secrets
of the connection's folder and its subfolders in the environment of production or UAT, their keys from tags,
comment and metadata; the secrets Flowyard makes for a credential carry `fy-own-<id>` and their keys in their
comment (a tag must exist before a secret can carry it: more rights for Flowyard's identity). A value is read
as written, never with Infisical's ${…} references expanded (they would reach other secrets with Flowyard's
identity, past the keys; review of plan 24, C1)."""
from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import quote

from . import keys as secret_keys
from .base import (BAD_REF, GONE, HIDDEN, NOT_OURS, READING_PRODUCTION, READING_UAT, SIGNING_IN, Secret, StoreFailed,
                   answered, call, failed, field_name, own_of, parts, secret_folder, step)

_TOKENS: dict[tuple[str, str, str], tuple[str, float]] = {}  # (site, client id, secret) -> (token, good until)
_LOCK = threading.Lock()


class Infisical:
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        self.name = name
        self.site = str(settings.get("site") or "").rstrip("/")
        self.project = str(settings.get("project_id") or "")
        self.environments = {"production": settings.get("production_environment") or "prod",
                             "uat": settings.get("uat_environment") or "staging"}
        self.folder = "/" + str(settings.get("folder") or "").strip("/")
        self.client_id, self.client_secret = str(settings.get("client_id") or ""), secret.get("client_secret", "")

    # --- signing in -------------------------------------------------------------------------------------

    def _token(self, again: bool = False) -> str:
        key = (self.site, self.client_id, self.client_secret)
        with _LOCK:
            found = _TOKENS.get(key)
            if found and not again and found[1] > time.monotonic():
                return found[0]
        answer = call(self.name, "POST", f"{self.site}/api/v1/auth/universal-auth/login", headers=[],
                      json_body={"clientId": self.client_id, "clientSecret": self.client_secret})
        body = answer.body if isinstance(answer.body, dict) else {}
        if answer.status != 200 or not body.get("accessToken"):
            raise failed(self.name, answer)
        lifetime = body.get("expiresIn") if isinstance(body.get("expiresIn"), (int, float)) else 300
        with _LOCK:  # renewed a little before it expires
            _TOKENS[key] = (body["accessToken"], time.monotonic() + max(1.0, lifetime * 0.8))
        return body["accessToken"]

    def _ask(self, method: str, path: str, *, params: list[tuple[str, str]] | None = None, body: Any = None) -> Any:
        for again in (False, True):
            answer = call(self.name, method, f"{self.site}{path}", params=params, json_body=body,
                          headers=[("Authorization", f"Bearer {self._token(again)}")])
            if answer.status != 401:
                return answer
        return answer

    # --- secrets ----------------------------------------------------------------------------------------

    def _where(self, environment: str) -> list[tuple[str, str]]:
        return [("projectId", self.project), ("environment", self.environments[environment])]

    def _reading(self, environment: str) -> list[tuple[str, str]]:
        return [*self._where(environment), ("expandSecretReferences", "false"), ("includeImports", "false")]

    def _split(self, ref: str) -> tuple[str, str]:
        try:
            found = parts(ref)
        except ValueError:
            raise StoreFailed(BAD_REF, secret=ref[:200], name=self.name) from None
        return "/".join([self.folder.rstrip("/"), *found[:-1]]) or "/", found[-1]

    @staticmethod
    def _keys(secret: dict[str, Any]) -> frozenset[str]:
        words = [str(secret.get("secretComment") or "")]
        words += [str(tag.get(name) or "") for tag in secret.get("tags") or [] if isinstance(tag, dict)
                  for name in ("slug", "name")]
        words += [str(one.get("value") or "") for one in secret.get("secretMetadata") or [] if isinstance(one, dict)]
        return frozenset(secret_keys.found_in(" ".join(words)))

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        """The secrets of the folder and its subfolders (those carrying one of `wanted` keys, when given)."""
        answer = self._ask("GET", "/api/v4/secrets", params=[*self._reading(environment), ("secretPath", self.folder),
                                                                 ("recursive", "true"), ("viewSecretValue", "false")])
        body = answered(self.name, answer, missing=())
        found = []
        for secret in body.get("secrets") or []:
            path = str(secret.get("secretPath") or "/")
            if path != self.folder and not path.startswith(self.folder.rstrip("/") + "/"):
                continue  # never what lies outside the connection's folder
            inner = path[len(self.folder):].strip("/")
            name = str(secret.get("secretKey") or "")
            carried = self._keys(secret)
            if wanted is None or carried & wanted:
                found.append(Secret(f"{inner}/{name}" if inner else name, carried,
                                    own_of(str(secret.get("secretComment") or ""))))
        return sorted(found, key=lambda one: one.ref)

    def _one(self, environment: str, path: str, name: str) -> dict[str, Any] | None:
        answer = self._ask("GET", f"/api/v4/secrets/{quote(name, safe='')}",
                           params=[*self._reading(environment), ("secretPath", path)])
        body = answered(self.name, answer, missing=(400, 404))
        if body is None:
            return None
        return body.get("secret") or None

    def read(self, environment: str, ref: str) -> tuple[str, frozenset[str]]:
        path, name = self._split(ref)
        secret = self._one(environment, path, name)
        if secret is None:
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        if secret.get("secretValueHidden"):  # what came is no value (the owner, 30. 11.: a token that did not sign in)
            raise StoreFailed(HIDDEN, name=self.name, secret=ref[:200])
        return str(secret.get("secretValue") or ""), self._keys(secret)

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        """The credential's own secrets made exactly `values` (field -> how it names them), in a folder of its
        own (plan 28: `existing` names the folder of a credential renamed; secrets from before plan 28, beside
        the others, move into it); an own secret of a field no longer there is deleted, and a folder left
        empty; never over a secret Flowyard did not make for it."""
        comment = " ".join([f"fy-own-{mark}", *sorted(keys)])
        # the folder of a credential renamed (its mark kept); one moved here from another place gets its new mark
        # (review of plan 28, I2: two connections to one project never take each other's folder)
        folder = next((ref.rpartition("/")[0] for ref in (existing or {}).values()
                       if ref.rpartition("/")[0].endswith(f"_{mark.upper()}")), "") or secret_folder(credential, mark)
        where = f"{self.folder.rstrip('/')}/{folder}"
        if values:  # a credential of the vault's secrets only has no folder (review of plan 28, I1)
            self._make_folder(environment, where)
        refs = {}
        for field, value in values.items():
            name = field_name(field)
            there = self._one(environment, where, name)
            if there is not None and own_of(str(there.get("secretComment") or "")) != mark:
                raise StoreFailed(NOT_OURS, secret=f"{folder}/{name}", name=self.name)
            body = {"projectId": self.project, "environment": self.environments[environment],
                    "secretPath": where, "secretValue": value, "secretComment": comment, "type": "shared"}
            answer = self._ask("PATCH" if there is not None else "POST", f"/api/v4/secrets/{quote(name, safe='')}",
                               body=body)
            if answer.status not in (200, 201):
                raise failed(self.name, answer)
            refs[field] = f"{folder}/{name}"
        emptied = set()
        for one in self._own(environment, mark):  # a field no longer there, or a secret from before plan 28
            if one.ref not in refs.values():
                self._delete(environment, one.ref)
                emptied.add(one.ref.rpartition("/")[0])
        for gone in emptied - {"", folder} | ({folder} if not refs else set()):
            self._drop_folder(environment, f"{self.folder.rstrip('/')}/{gone}")
        return refs

    def _own(self, environment: str, mark: str) -> list[Secret]:
        return [one for one in self.list(environment) if one.own == mark]

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        comment = " ".join([f"fy-own-{mark}", *sorted(keys)])
        for one in self._own(environment, mark):
            path, name = self._split(one.ref)
            answer = self._ask("PATCH", f"/api/v4/secrets/{quote(name, safe='')}",
                               body={"projectId": self.project, "environment": self.environments[environment],
                                     "secretPath": path, "secretComment": comment, "type": "shared"})
            if answer.status != 200:
                raise failed(self.name, answer)

    def _delete(self, environment: str, ref: str) -> None:
        path, name = self._split(ref)
        answer = self._ask("DELETE", f"/api/v4/secrets/{quote(name, safe='')}",
                           body={"projectId": self.project, "environment": self.environments[environment],
                                 "secretPath": path, "type": "shared"})
        if answer.status not in (200, 404):
            raise failed(self.name, answer)

    def delete_own(self, environment: str, mark: str) -> None:
        emptied = set()
        for one in self._own(environment, mark):
            self._delete(environment, one.ref)
            emptied.add(one.ref.rpartition("/")[0])
        # its folder (plan 28), when nothing else is in it; also one a write that failed left empty (review, I1)
        emptied |= {name for name in self._folders(environment, self.folder) or set()
                    if name.endswith(f"_{mark.upper()}")}
        for gone in emptied - {""}:
            self._drop_folder(environment, f"{self.folder.rstrip('/')}/{gone}")

    # --- folders (plan 28: Infisical's /api/v2/folders) -------------------------------------------------

    def _folders(self, environment: str, path: str) -> set[str] | None:
        """The names of the folders right under `path`; None when `path` is no folder."""
        answer = self._ask("GET", "/api/v2/folders", params=[*self._where(environment), ("path", path)])
        body = answered(self.name, answer, missing=(400, 404))
        if body is None:
            return None
        return {str(one.get("name") or "") for one in body.get("folders") or [] if isinstance(one, dict)}

    def _make_folder(self, environment: str, path: str) -> None:
        """`path` a folder, each of its levels made when missing (one made meanwhile by another is fine)."""
        parent = "/"
        for part in [one for one in path.strip("/").split("/") if one]:
            if part not in (self._folders(environment, parent) or set()):
                answer = self._ask("POST", "/api/v2/folders", body={
                    "projectId": self.project, "environment": self.environments[environment], "name": part,
                    "path": parent})
                if answer.status not in (200, 201) and part not in (self._folders(environment, parent) or set()):
                    raise failed(self.name, answer)
            parent = f"{parent.rstrip('/')}/{part}"

    def _drop_folder(self, environment: str, path: str) -> None:
        """The folder `path` deleted when nothing is in it, no secret and no folder; never forced, so a folder
        holding a secret Flowyard did not make stays (and so does one Infisical refuses to delete)."""
        holds = self._ask("GET", "/api/v4/secrets", params=[*self._reading(environment), ("secretPath", path),
                                                            ("recursive", "true"), ("viewSecretValue", "false")])
        if holds.status != 200 or not isinstance(holds.body, dict) or holds.body.get("secrets") \
                or self._folders(environment, path) != set():
            return
        parent, _, name = path.rstrip("/").rpartition("/")
        self._ask("DELETE", f"/api/v2/folders/{quote(name, safe='')}", body={
            "projectId": self.project, "environment": self.environments[environment], "path": parent or "/"})

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in (("production", READING_PRODUCTION), ("uat", READING_UAT)):
            with step(key, where=f"{self.environments[environment]}, {self.folder}"):
                self.list(environment)
