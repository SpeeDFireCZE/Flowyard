# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of Infisical (spec 2026-11-29-flowyard-secret-stores-design.md; plan 24, Task 2), its API v4:
Universal Auth (the access token kept until shortly before it expires, signed in again on a 401), the secrets
of the connection's folder and its subfolders in the environment of production or UAT, their keys from tags,
comment and metadata; the secrets Flowyard makes for a credential are in a folder of their own, its name and mark, and
carry `fy-own-<mark>` and their keys in their comment (a tag must exist before a secret can carry it: more rights for
Flowyard's identity). A value is read as written, never with Infisical's ${…} references expanded (they would reach
other secrets with Flowyard's identity, past the keys; review of plan 24, C1)."""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from . import keys as secret_keys
from .base import (BAD_REF, GONE, HIDDEN, NOT_OURS, READING, SIGNING_IN, Client, Secret, StoreFailed, field_name, own_of,
                   parts, secret_folder, step)


class Infisical(Client):
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        super().__init__(name, secret)
        self.site = str(settings.get("site") or "").rstrip("/")
        self.project = str(settings.get("project_id") or "")
        self.environments = {"production": settings.get("production_environment") or "prod",
                             "uat": settings.get("uat_environment") or "staging"}
        self.folder = "/" + str(settings.get("folder") or "").strip("/")
        self.client_id, self.client_secret = str(settings.get("client_id") or ""), secret.get("client_secret", "")
        self.account = (self.site, self.client_id, self.client_secret)

    # --- signing in -------------------------------------------------------------------------------------

    def _sign_in(self) -> tuple[str, Any]:
        answer = self._call("POST", f"{self.site}/api/v1/auth/universal-auth/login", headers=[],
                            json_body={"clientId": self.client_id, "clientSecret": self.client_secret})
        body = answer.fields
        if answer.status != 200 or not body.get("accessToken"):
            raise self._failed(answer)
        return body["accessToken"], body.get("expiresIn")

    def _ask(self, method: str, path: str, *, params: list[tuple[str, str]] | None = None, body: Any = None) -> Any:
        hide = [body["secretValue"]] if isinstance(body, dict) and body.get("secretValue") else []
        return self._with_token(401, lambda token: self._call(method, f"{self.site}{path}", params=params, json_body=body,
                                                              hide=hide, headers=[("Authorization", f"Bearer {token}")]))

    # --- secrets ----------------------------------------------------------------------------------------

    def _where(self, environment: str) -> list[tuple[str, str]]:
        return [("projectId", self.project), ("environment", self.environments[environment])]

    def _reading(self, environment: str) -> list[tuple[str, str]]:
        return [*self._where(environment), ("expandSecretReferences", "false"), ("includeImports", "false")]

    def _in(self, inner: str) -> str:
        """A path inside the connection's folder as Infisical names it."""
        return "/".join([self.folder.rstrip("/"), inner]) if inner else self.folder

    def _split(self, ref: str) -> tuple[str, str]:
        try:
            found = parts(ref)
        except ValueError:
            raise StoreFailed(BAD_REF, secret=ref[:200], name=self.name) from None
        return self._in("/".join(found[:-1])), found[-1]

    @staticmethod
    def _keys(secret: dict[str, Any]) -> frozenset[str]:
        words = [str(secret.get("secretComment") or "")]
        words += [str(tag.get(name) or "") for tag in secret.get("tags") or [] if isinstance(tag, dict)
                  for name in ("slug", "name")]
        words += [str(one.get("value") or "") for one in secret.get("secretMetadata") or [] if isinstance(one, dict)]
        return secret_keys.found_in(" ".join(words))

    @staticmethod
    def _mark(secret: dict[str, Any]) -> str | None:
        return own_of(str(secret.get("secretComment") or ""))

    def _secrets(self, environment: str, path: str, *, recursive: bool = False) -> dict[str, dict[str, Any]] | None:
        """The secrets of a folder (`recursive`: of those in it too), without their values, by their paths inside the
        connection's; None when it is no folder."""
        answer = self._ask("GET", "/api/v4/secrets", params=[
            *self._reading(environment), ("secretPath", path), ("recursive", str(recursive).lower()),
            ("viewSecretValue", "false")])
        if answer.status in (400, 404) and path != self.folder:
            return None
        found = {}
        for secret in (self._answered(answer, missing=()) or {}).get("secrets") or []:
            where = str(secret.get("secretPath") or path)
            if where == self.folder or where.startswith(self.folder.rstrip("/") + "/"):  # never what lies outside it
                found[f"{where[len(self.folder):].strip('/')}/{secret.get('secretKey') or ''}".strip("/")] = secret
        return found

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        """The secrets of the folder and its subfolders (those carrying one of `wanted` keys, when given)."""
        there = self._secrets(environment, self.folder, recursive=True) or {}

        def look(ref: str) -> list[Secret]:
            self._split(ref)  # one no credential could name is not offered
            carried = self._keys(there[ref])
            return [Secret(ref, carried, self._mark(there[ref]))] \
                if wanted is None or carried & wanted else []

        return self._offered(there, look)

    def _one(self, environment: str, path: str, name: str) -> dict[str, Any] | None:
        answer = self._ask("GET", f"/api/v4/secrets/{quote(name, safe='')}",
                           params=[*self._reading(environment), ("secretPath", path)])
        return (self._answered(answer, missing=(400, 404)) or {}).get("secret") or None

    def read(self, environment: str, ref: str) -> Secret:
        path, name = self._split(ref)
        secret = self._one(environment, path, name)
        if secret is None:
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        if secret.get("secretValueHidden"):  # what came is no value (the owner, 30. 11.: a token that did not sign in)
            raise StoreFailed(HIDDEN, name=self.name, secret=ref[:200])
        return Secret(ref, self._keys(secret), self._mark(secret),
                      str(secret.get("secretValue") or ""))

    # --- a credential's own, in its folder (plan 28: Infisical's /api/v2/folders) --------------------------

    def _own_folder(self, environment: str, mark: str) -> str | None:
        """The name of the folder of the credential's own secrets, whatever the credential was called when it was
        made."""
        return next((name for name in sorted(self._folders(environment, self.folder) or ())
                     if name.endswith(f"_{mark.upper()}")), None)

    def _own(self, environment: str, folder: str | None, mark: str) -> list[str]:
        there = self._secrets(environment, self._in(folder)) or {} if folder else {}
        return [ref for ref, secret in there.items() if self._mark(secret) == mark]

    def holds(self, environment: str, mark: str) -> bool:
        return bool(self._own(environment, self._own_folder(environment, mark), mark))

    def _write(self, method: str, environment: str, path: str, name: str, **body: Any) -> None:
        answer = self._ask(method, f"/api/v4/secrets/{quote(name, safe='')}", body={
            "projectId": self.project, "environment": self.environments[environment], "secretPath": path,
            "type": "shared", **body})
        if answer.status not in ((200, 404) if method == "DELETE" else (200, 201)):
            raise self._failed(answer)

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        """The credential's own secrets made exactly `values` (field -> how it names them), in a folder of its
        own (plan 28: `existing` names the folder of a credential renamed); an own secret of a field no longer there is
        deleted; never over a secret Flowyard did not make for it."""
        comment = " ".join([f"fy-own-{mark}", *sorted(keys)])
        # the folder of a credential renamed (its mark kept); one moved here from another place gets its new mark
        # (review of plan 28, I2: two connections to one project never take each other's folder)
        folder = next((ref.rpartition("/")[0] for ref in (existing or {}).values()
                       if ref.rpartition("/")[0].endswith(f"_{mark.upper()}")), "") or secret_folder(credential, mark)
        self._make_folder(environment, self._in(folder))
        there = self._secrets(environment, self._in(folder)) or {}
        refs = {field: f"{folder}/{field_name(field)}" for field in values}
        for ref in refs.values():
            if ref in there and self._mark(there[ref]) != mark:
                raise StoreFailed(NOT_OURS, secret=ref, name=self.name)
        for field, ref in refs.items():
            self._write("PATCH" if ref in there else "POST", environment, self._in(folder), field_name(field),
                        secretValue=values[field], secretComment=comment)
        for ref, secret in there.items():  # a field no longer there
            if ref not in refs.values() and self._mark(secret) == mark:
                self._write("DELETE", environment, *self._split(ref))
        return refs

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        comment = " ".join([f"fy-own-{mark}", *sorted(keys)])
        for ref in self._own(environment, self._own_folder(environment, mark), mark):
            self._write("PATCH", environment, *self._split(ref), secretComment=comment)

    def delete_own(self, environment: str, mark: str) -> None:
        folder = self._own_folder(environment, mark)
        for ref in self._own(environment, folder, mark):
            self._write("DELETE", environment, *self._split(ref))
        if folder:  # also one a write that failed left empty (review, I1)
            self._drop_folder(environment, self._in(folder))

    def _folders(self, environment: str, path: str) -> set[str] | None:
        """The names of the folders right under `path`; None when `path` is no folder."""
        answer = self._ask("GET", "/api/v2/folders", params=[*self._where(environment), ("path", path)])
        body = self._answered(answer, missing=(400, 404))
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
                    raise self._failed(answer)
            parent = f"{parent.rstrip('/')}/{part}"

    def _drop_folder(self, environment: str, path: str) -> None:
        """The folder `path` deleted when nothing is in it, no secret and no folder; never forced, so a folder
        holding a secret Flowyard did not make stays (and so does one Infisical refuses to delete)."""
        if self._secrets(environment, path, recursive=True) or self._folders(environment, path) != set():
            return
        parent, _, name = path.rstrip("/").rpartition("/")
        self._ask("DELETE", f"/api/v2/folders/{quote(name, safe='')}", body={
            "projectId": self.project, "environment": self.environments[environment], "path": parent or "/"})

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in READING:
            with step(key, where=f"{self.environments[environment]}, {self.folder}"):
                self._secrets(environment, self.folder, recursive=True)
