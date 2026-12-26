# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small Infisical and Vault servers for the tests (plan 24): as much of their HTTP APIs as Flowyard uses.

Infisical (API v4): Universal Auth login, list (recursive, with comments, tags and metadata), read, create,
update and delete secrets by project, environment and path. Vault: tokens and AppRole, a namespace, KV
version 2 (data, metadata with custom_metadata, list), the token of one's own looked up and renewed. Each keeps what it
was asked (`log`), refuses a request without its token, and calls `asked(line)` first, where a test looks at Flowyard or
answers something else."""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from flowyard.models import Project
from flowyard.secrets import connections, keys
from tests._world import build
from tests.fakes.http import Handler


@dataclass
class Infisical:
    client_id: str = "flowyard-id"
    client_secret: str = "flowyard-s3cret"
    project: str = "proj-1"
    lifetime: int = 3600  # seconds an access token lives
    # (environment, path, name) -> {"value", "comment", "tags": [slugs], "metadata": {key: value}}
    secrets: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    tokens: dict[str, float] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    # the identity may describe secrets but not read their values (no Read Value): their values come hidden
    values_hidden: bool = False
    # (environment, path) of each folder but the root (plan 28): a secret goes only into a folder there
    folders: set[tuple[str, str]] = field(default_factory=set)
    asked: Callable[[str], Any] | None = None  # what it gives, (status, body), is the answer

    def put(self, environment: str, path: str, name: str, value: str, comment: str = "", tags: tuple[str, ...] = (),
            metadata: dict[str, str] | None = None) -> None:
        """A secret put there by somebody (a test): its folders made as Infisical's own pages would."""
        parts = [part for part in path.strip("/").split("/") if part]
        self.folders.update((environment, "/" + "/".join(parts[:end])) for end in range(1, len(parts) + 1))
        self.secrets[(environment, path, name)] = {"value": value, "comment": comment, "tags": list(tags),
                                                   "metadata": dict(metadata or {})}

    def is_folder(self, environment: str, path: str) -> bool:
        return path == "/" or (environment, path) in self.folders


@dataclass
class Vault:
    token: str = "vault-t0ken"
    role_id: str = "role-1"
    secret_id: str = "secret-1"
    namespace: str = ""
    mount: str = "secret"
    # path under the mount -> {"data": {...}, "custom_metadata": {...}}
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    tokens: set[str] = field(default_factory=set)
    log: list[str] = field(default_factory=list)
    forbidden: set[str] = field(default_factory=set)  # "metadata POST", "data GET <path>" … answered 403
    asked: Callable[[str], Any] | None = None  # as Infisical's
    token_left: int = 0  # seconds the token of one's own has, of `token_whole`; 0: it does not end
    token_whole: int = 0
    token_renews: bool = True

    def put(self, path: str, data: dict[str, str], metadata: dict[str, str] | None = None) -> None:
        self.entries[path] = {"data": dict(data), "custom_metadata": dict(metadata or {})}


class _InfisicalHandler(Handler):
    world: Infisical

    def _body(self) -> dict[str, Any]:
        return json.loads(self.content() or b"{}")

    def _signed_in(self) -> bool:
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        return self.world.tokens.get(token, 0) > time.monotonic()

    def _value(self, environment: str, value: str, expand: bool) -> str:
        """As Infisical does unless told not to: ${NAME} and ${env.path.NAME} become those secrets' values."""
        if not expand:
            return value
        import re

        def other(match: Any) -> str:
            parts = match.group(1).split(".")
            env, name = (parts[0], parts[-1]) if len(parts) > 1 else (environment, parts[0])
            found = [one for (e, _p, n), one in self.world.secrets.items() if e == env and n == name]
            return found[0]["value"] if found else match.group(0)

        return re.sub(r"\$\{([^}]+)\}", other, value)

    def _secret(self, environment: str, path: str, name: str, found: dict[str, Any], expand: bool = True) -> dict[str, Any]:
        hidden = self.world.values_hidden
        return {"secretKey": name, "secretValue": "<hidden>" if hidden else self._value(environment, found["value"], expand),
                "secretValueHidden": hidden, "secretComment": found["comment"],
                "secretPath": path, "environment": environment, "type": "shared", "version": 1,
                "tags": [{"id": slug, "slug": slug, "name": slug, "color": "#000"} for slug in found["tags"]],
                "secretMetadata": [{"key": key, "value": value} for key, value in found["metadata"].items()]}

    def _route(self, method: str) -> None:
        world, url = self.world, urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        world.log.append(f"{method} {url.path}")
        other = world.asked(world.log[-1]) if world.asked is not None else None
        if other is not None:
            return self.answer(*other)
        if method == "POST" and url.path == "/api/v1/auth/universal-auth/login":
            body = self._body()
            if (body.get("clientId"), body.get("clientSecret")) != (world.client_id, world.client_secret):
                return self.answer(401, {"message": "Invalid credentials"})
            token = secrets.token_hex(8)
            world.tokens[token] = time.monotonic() + world.lifetime
            return self.answer(200, {"accessToken": token, "expiresIn": world.lifetime,
                                     "accessTokenMaxTTL": 86400, "tokenType": "Bearer"})
        if not self._signed_in():
            return self.answer(401, {"message": "Token missing or expired"})
        body = self._body() if method in ("POST", "PATCH", "DELETE") else {}
        given = {**query, **body}
        if given.get("projectId") != world.project:
            return self.answer(404, {"message": "Project not found"})
        environment, path = given.get("environment", ""), given.get("secretPath", "/") or "/"
        if url.path.startswith("/api/v2/folders"):
            return self._folder(method, url.path, given)
        if method == "GET" and url.path == "/api/v4/secrets":
            recursive = query.get("recursive") == "true"
            expand = query.get("expandSecretReferences", "true") != "false"
            found = [self._secret(env, where, name, one, expand) for (env, where, name), one in sorted(world.secrets.items())
                     if env == environment and (where == path or (recursive and where.startswith(path.rstrip("/") + "/")))]
            return self.answer(200, {"secrets": found, "imports": []})
        name = unquote(url.path.removeprefix("/api/v4/secrets/"))
        key = (environment, path, name)
        if method == "GET":
            if key not in world.secrets:
                return self.answer(404, {"message": f"Secret with name '{name}' not found"})
            return self.answer(200, {"secret": self._secret(environment, path, name, world.secrets[key],
                                                            query.get("expandSecretReferences", "true") != "false")})
        if method == "POST":
            if key in world.secrets:
                return self.answer(400, {"message": "Secret already exist"})
            if not world.is_folder(environment, path):
                return self.answer(404, {"message": f"Folder with path '{path}' not found"})
            world.put(environment, path, name, body.get("secretValue", ""), body.get("secretComment", ""))
            return self.answer(200, {"secret": self._secret(environment, path, name, world.secrets[key])})
        if method == "PATCH":
            if key not in world.secrets:
                return self.answer(404, {"message": "Secret not found"})
            if "secretValue" in body:
                world.secrets[key]["value"] = body["secretValue"]
            if "secretComment" in body:
                world.secrets[key]["comment"] = body["secretComment"]
            return self.answer(200, {"secret": self._secret(environment, path, name, world.secrets[key])})
        if method == "DELETE":
            gone = world.secrets.pop(key, None)
            if gone is None:
                return self.answer(404, {"message": "Secret not found"})
            return self.answer(200, {"secret": self._secret(environment, path, name, gone)})
        return self.answer(404, {"message": "no such route"})

    def _folder(self, method: str, path: str, given: dict[str, Any]) -> None:
        """Infisical's folders (its documented /api/v2/folders): listed under a path, made, and deleted; a
        folder with something in it refused without forceDelete (what the documentation leaves open)."""
        world, environment = self.world, given.get("environment", "")
        where = "/" + "/".join(part for part in str(given.get("path") or "/").strip("/").split("/") if part)
        if not world.is_folder(environment, where):
            return self.answer(404, {"message": f"Folder with path '{where}' not found"})
        under = [one for env, one in sorted(world.folders) if env == environment and one.rpartition("/")[0] == where.rstrip("/")]
        if method == "GET":
            return self.answer(200, {"folders": [{"id": one, "name": one.rpartition("/")[2]} for one in under]})
        name = unquote(path.removeprefix("/api/v2/folders").strip("/")) or str(given.get("name") or "")
        full = f"{where.rstrip('/')}/{name}"
        if method == "POST":
            if (environment, full) in world.folders:
                return self.answer(400, {"message": "Folder already exists"})
            world.folders.add((environment, full))
            return self.answer(200, {"folder": {"id": full, "name": name, "path": full}})
        if method == "DELETE":
            if (environment, full) not in world.folders:
                return self.answer(404, {"message": "Folder not found"})
            inside = [key for key in world.secrets if key[0] == environment and (key[1] == full or key[1].startswith(full + "/"))]
            inside += [one for env, one in world.folders if env == environment and one.startswith(full + "/")]
            if inside and not given.get("forceDelete"):
                return self.answer(400, {"message": "Folder is not empty"})
            world.folders.discard((environment, full))
            return self.answer(200, {"folder": {"id": full, "name": name}})
        return self.answer(404, {"message": "no such route"})

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PATCH(self) -> None:
        self._route("PATCH")

    def do_DELETE(self) -> None:
        self._route("DELETE")


class _VaultHandler(Handler):
    world: Vault

    def _body(self) -> dict[str, Any]:
        return json.loads(self.content() or b"{}")

    def _route(self, method: str) -> None:
        world, url = self.world, urlsplit(self.path)
        query = parse_qs(url.query)
        world.log.append(f"{method} {url.path}{'?list' if 'list' in query else ''} ns={self.headers.get('X-Vault-Namespace', '')}")
        other = world.asked(world.log[-1]) if world.asked is not None else None
        if other is not None:
            return self.answer(*other)
        if world.namespace and self.headers.get("X-Vault-Namespace") != world.namespace:
            return self.answer(403, {"errors": ["permission denied"]})
        if method == "POST" and url.path == "/v1/auth/approle/login":
            body = self._body()
            if (body.get("role_id"), body.get("secret_id")) != (world.role_id, world.secret_id):
                return self.answer(400, {"errors": ["invalid role or secret ID"]})
            token = secrets.token_hex(8)
            world.tokens.add(token)
            return self.answer(200, {"auth": {"client_token": token, "lease_duration": 3600, "renewable": True}})
        given = self.headers.get("X-Vault-Token")
        if given != world.token and given not in world.tokens:
            return self.answer(403, {"errors": ["permission denied"]})
        if url.path == "/v1/auth/token/lookup-self":
            return self.answer(200, {"data": {"ttl": world.token_left, "creation_ttl": world.token_whole,
                                              "renewable": world.token_renews}})
        if url.path == "/v1/auth/token/renew-self" and method == "POST":
            world.token_left = world.token_whole
            return self.answer(200, {"auth": {"client_token": world.token, "lease_duration": world.token_left}})
        prefix = f"/v1/{world.mount}/"
        if not url.path.startswith(prefix):
            return self.answer(404, {"errors": []})
        kind, _, path = url.path[len(prefix):].partition("/")
        path = path.strip("/")
        if f"{kind} {method}" in world.forbidden or f"{kind} {method} {path}" in world.forbidden:
            return self.answer(403, {"errors": ["1 error occurred:\n\t* permission denied\n\n"]})
        if kind == "metadata" and method == "GET" and "list" in query:
            below = sorted({key[len(path) + 1:].split("/")[0] + ("/" if "/" in key[len(path) + 1:] else "")
                            for key in world.entries if key.startswith(path + "/")})
            if not below:
                return self.answer(404, {"errors": []})
            return self.answer(200, {"data": {"keys": below}})
        if kind == "metadata" and method == "GET":
            if path not in world.entries:
                return self.answer(404, {"errors": []})
            return self.answer(200, {"data": {"custom_metadata": world.entries[path]["custom_metadata"] or None,
                                              "current_version": 1}})
        if kind == "metadata" and method == "POST":
            entry = world.entries.setdefault(path, {"data": {}, "custom_metadata": {}})
            entry["custom_metadata"] = dict(self._body().get("custom_metadata") or {})
            return self.answer(204, {})
        if kind == "metadata" and method == "DELETE":
            world.entries.pop(path, None)
            return self.answer(204, {})
        if kind == "data" and method == "GET":
            if path not in world.entries or not world.entries[path]["data"]:
                return self.answer(404, {"errors": []})
            return self.answer(200, {"data": {"data": world.entries[path]["data"], "metadata": {"version": 1}}})
        if kind == "data" and method == "POST":
            entry = world.entries.setdefault(path, {"data": {}, "custom_metadata": {}})
            entry["data"] = dict(self._body().get("data") or {})
            return self.answer(200, {"data": {"version": 1}})
        return self.answer(405, {"errors": ["unsupported"]})

    def do_GET(self) -> None:
        self._route("GET")

    def do_POST(self) -> None:
        self._route("POST")

    def do_DELETE(self) -> None:
        self._route("DELETE")


def start(world: Infisical | Vault) -> tuple[ThreadingHTTPServer, str]:
    """The server of `world` on 127.0.0.1; (the server, its address)."""
    base = _InfisicalHandler if isinstance(world, Infisical) else _VaultHandler
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (base,), {"world": world}))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@contextmanager
def of_a_company(client) -> Iterator[tuple[dict, dict, Vault]]:
    """The world of tests/_world.py with a connection to a vault ("Company Vault", ids["store"]) that holds a secret of the
    project finance (shared) and one of Mia's own (mine)."""
    people, ids = build(client.app.state.database)
    fake = Vault()
    server, address = start(fake)
    with client.app.state.database.session() as db:
        ids["store"] = connections.create(db, people["owner"], client.app.state.secret_box, name="Company Vault", kind="vault",
                                          values={"address": address, "auth": "token", "token": "vault-t0ken"}).id
        finance_key = keys.key_of(db, db.get(Project, ids["finance"]))
        other_key = keys.key_of(db, db.get(Project, ids["mia"]))
    fake.put("flowyard/production/shared", {"token": "shared-tok"}, {"flowyard": finance_key})
    fake.put("flowyard/production/mine", {"token": "mine-tok"}, {"flowyard": other_key})
    try:
        yield people, ids, fake
    finally:
        server.shutdown()
        server.server_close()
