# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of Azure Key Vault (plan 46; the owner chose it on 4. 12.): a service principal (tenant, client ID,
client secret: its token from login.microsoftonline.com kept for most of its life), the vault's address, a name
prefix for production and one for UAT (Key Vault's names are letters, digits and -). A secret is a name under the
prefix; its value a JSON object (content type application/json: a credential names one key as `<name>#<key>`) or a
text (named `<name>`). Its keys of projects and workflows are its tag `flowyard`; Flowyard's own secret of a
credential is `<prefix><mark>` with the tag `flowyard_own`."""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, urlsplit

from . import keys as secret_keys
from .base import BAD_REF, GONE, NOT_OURS, READING, SIGNING_IN, Client, Secret, StoreFailed, fields_in, own_in, step

API = "7.4"
LOGIN = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
SCOPE = "https://vault.azure.net/.default"
NAME = re.compile(r"[0-9A-Za-z-]{1,127}")
JSON_TYPE = "application/json"
MAX_PAGES = 200  # of 25: Azure gives the names of the whole vault, not of a prefix


class Azure(Client):
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        super().__init__(name, secret)
        self.address = str(settings.get("azure_vault_url") or "").rstrip("/")
        self.tenant = str(settings.get("azure_tenant_id") or "")
        self.client_id = str(settings.get("azure_client_id") or "")
        self.prefixes = {"production": str(settings.get("azure_production_prefix") or "flowyard-production-"),
                         "uat": str(settings.get("azure_uat_prefix") or "flowyard-uat-")}
        self.client_secret = secret.get("azure_client_secret", "")
        self.account = (self.tenant, self.client_id, self.client_secret)

    # --- signing in -------------------------------------------------------------------------------------

    def _sign_in(self) -> tuple[str, Any]:
        answer = self._call("POST", LOGIN.format(tenant=quote(self.tenant, safe="")), headers=[],
                            data={"grant_type": "client_credentials", "client_id": self.client_id,
                                  "client_secret": self.client_secret, "scope": SCOPE})
        body = answer.fields
        if answer.status != 200 or not body.get("access_token"):
            words = body.get("error_description") or body.get("error") or ""
            raise self._refused(type(answer)(status=answer.status, headers={}, body={"message": str(words)}))
        return body["access_token"], body.get("expires_in")

    def _ask(self, method: str, url: str, body: Any = None, *, hide: Any = ()) -> Any:
        joined = url
        if "api-version=" not in url:
            joined += ("&" if "?" in url else "?") + f"api-version={API}"
        return self._with_token(401, lambda token: self._call(method, joined, json_body=body, hide=hide,
                                                              headers=[("Authorization", f"Bearer {token}")]))

    def _failed(self, answer: Any) -> StoreFailed:
        error = answer.fields.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        return super()._failed(type(answer)(status=answer.status, headers={}, body={"message": message or ""}))

    # --- secrets ----------------------------------------------------------------------------------------

    def _name(self, environment: str, inner: str) -> str:
        whole = self.prefixes[environment] + inner
        if not inner or not NAME.fullmatch(whole):
            raise StoreFailed(BAD_REF, secret=inner[:200], name=self.name)
        return whole

    def _secrets(self, environment: str, pages: int = MAX_PAGES) -> dict[str, dict[str, Any]]:
        """The secrets under the environment's prefix, by their names inside it."""
        found, url = {}, f"{self.address}/secrets?maxresults=25"
        for _page in range(pages):
            body = self._answered(self._ask("GET", url), missing=()) or {}
            for one in body.get("value") or []:
                name = str(one.get("id") or "").rstrip("/").rpartition("/")[2]
                if name.startswith(self.prefixes[environment]):
                    found[name[len(self.prefixes[environment]):]] = one
            following = body.get("nextLink")
            if not following or urlsplit(following).hostname != urlsplit(self.address).hostname:
                return found
            url = following
        self.cut = True
        return found

    def _get(self, name: str) -> dict[str, Any] | None:
        return self._answered(self._ask("GET", f"{self.address}/secrets/{quote(name)}"))

    @staticmethod
    def _fields(found: dict[str, Any]) -> dict[str, str] | None:
        return fields_in(str(found.get("value") or "")) if found.get("contentType") == JSON_TYPE else None

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        there = self._secrets(environment)

        def look(inner: str) -> list[Secret]:
            tags = there[inner].get("tags") or {}
            carried = secret_keys.found_in(str(tags.get("flowyard") or ""))
            if wanted is not None and not carried & wanted:
                return []
            name = self._name(environment, inner)
            fields = self._fields(self._get(name) or {}) if there[inner].get("contentType") == JSON_TYPE else None
            refs = [f"{inner}#{key}" for key in fields] if fields is not None else [inner]
            return [Secret(ref, carried, own_in(tags)) for ref in refs]

        return self._offered(there, look)

    def read(self, environment: str, ref: str) -> Secret:
        inner, hashed, key = ref.partition("#")
        name = self._name(environment, inner)
        found = self._once(name, lambda: self._get(name)) or {}
        fields = self._fields(found) or {} if hashed else {key: str(found.get("value") or "")}
        if not found or key not in fields:
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        tags = found.get("tags") or {}
        return Secret(ref, secret_keys.found_in(str(tags.get("flowyard") or "")), own_in(tags), fields[key])

    def holds(self, environment: str, mark: str) -> bool:
        return own_in((self._get(self._name(environment, mark)) or {}).get("tags")) == mark

    def _put(self, name: str, values: dict[str, str], keys: set[str], mark: str) -> None:
        answer = self._ask("PUT", f"{self.address}/secrets/{quote(name)}",
                           {"value": json.dumps(values), "contentType": JSON_TYPE,
                            "tags": {"flowyard": " ".join(sorted(keys))[:256], "flowyard_own": mark}},
                           hide=values.values())
        if answer.status != 200:
            raise self._failed(answer)

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        self._seen.clear()
        name = self._name(environment, mark)
        found = self._get(name)
        if found is not None and own_in(found.get("tags")) != mark:
            raise StoreFailed(NOT_OURS, secret=name, name=self.name)
        self._put(name, values, keys, mark)
        return {field: f"{mark}#{field}" for field in values}

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        name = self._name(environment, mark)
        found = self._get(name)
        if found is not None and own_in(found.get("tags")) == mark:
            self._put(name, self._fields(found) or {}, keys, mark)  # a new version with the new keys

    def delete_own(self, environment: str, mark: str) -> None:
        self._seen.clear()
        if self.holds(environment, mark):
            answer = self._ask("DELETE", f"{self.address}/secrets/{quote(self._name(environment, mark))}")
            if answer.status not in (200, 204, 404):
                raise self._failed(answer)

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in READING:
            with step(key, where=self.prefixes[environment]):
                self._secrets(environment, pages=1)
