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
import threading
import time
from typing import Any
from urllib.parse import quote, urlsplit

from . import keys as secret_keys
from .base import (BAD_REF, GONE, MARK, NOT_OURS, READING_PRODUCTION, READING_UAT, SIGNING_IN, Secret, StoreFailed,
                   call, failed, step)

API = "7.4"
LOGIN = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
SCOPE = "https://vault.azure.net/.default"
NAME = re.compile(r"[0-9A-Za-z-]{1,127}")
JSON_TYPE = "application/json"
MAX_PAGES = 50
_TOKENS: dict[tuple[str, str, str], tuple[str, float]] = {}
_LOCK = threading.Lock()


class Azure:
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        self.name = name
        self.address = str(settings.get("azure_vault_url") or "").rstrip("/")
        self.tenant = str(settings.get("azure_tenant_id") or "")
        self.client_id = str(settings.get("azure_client_id") or "")
        self.prefixes = {"production": str(settings.get("azure_production_prefix") or "flowyard-production-"),
                         "uat": str(settings.get("azure_uat_prefix") or "flowyard-uat-")}
        self.client_secret = secret.get("azure_client_secret", "")

    # --- signing in -------------------------------------------------------------------------------------

    def _token(self, again: bool = False) -> tuple[str, bool]:
        key = (self.tenant, self.client_id, self.client_secret)
        with _LOCK:
            found = _TOKENS.get(key)
            if found and not again and found[1] > time.monotonic():
                return found[0], False
        answer = call(self.name, "POST", LOGIN.format(tenant=quote(self.tenant, safe="")), headers=[],
                      data={"grant_type": "client_credentials", "client_id": self.client_id,
                            "client_secret": self.client_secret, "scope": SCOPE})
        body = answer.body if isinstance(answer.body, dict) else {}
        if answer.status != 200 or not body.get("access_token"):
            words = body.get("error_description") or body.get("error") or ""
            raise failed(self.name, type(answer)(status=401, headers={}, body={"message": str(words)}))
        lasts = body.get("expires_in") if isinstance(body.get("expires_in"), (int, float)) else 300
        with _LOCK:
            _TOKENS[key] = (body["access_token"], time.monotonic() + max(1.0, float(lasts) * 0.8))
        return body["access_token"], True

    def _ask(self, method: str, url: str, body: Any = None) -> Any:
        joined = url
        if "api-version=" not in url:
            joined += ("&" if "?" in url else "?") + f"api-version={API}"
        for again in (False, True):
            token, fresh = self._token(again)
            answer = call(self.name, method, joined, json_body=body, headers=[("Authorization", f"Bearer {token}")])
            if answer.status != 401 or fresh:
                return answer
        return answer

    @staticmethod
    def _error(answer: Any) -> Any:
        body = answer.body if isinstance(answer.body, dict) else {}
        found = body.get("error") if isinstance(body.get("error"), dict) else {}
        return type(answer)(status=answer.status, headers={}, body={"message": found.get("message") or ""})

    # --- secrets ----------------------------------------------------------------------------------------

    def _name(self, environment: str, inner: str) -> str:
        whole = self.prefixes[environment] + inner
        if not inner or not NAME.fullmatch(whole):
            raise StoreFailed(BAD_REF, secret=inner[:200], name=self.name)
        return whole

    @staticmethod
    def _own(tags: dict[str, str]) -> str | None:
        own = str(tags.get("flowyard_own") or "")
        return own if MARK.fullmatch(own) else None

    def _secrets(self, environment: str) -> list[dict[str, Any]]:
        found, url = [], f"{self.address}/secrets?maxresults=25"
        for _page in range(MAX_PAGES):
            answer = self._ask("GET", url)
            if answer.status != 200 or not isinstance(answer.body, dict):
                raise failed(self.name, self._error(answer))
            for one in answer.body.get("value") or []:
                name = str(one.get("id") or "").rstrip("/").rpartition("/")[2]
                if name.startswith(self.prefixes[environment]):
                    found.append({**one, "name": name})
            following = answer.body.get("nextLink")
            if not following or urlsplit(following).hostname != urlsplit(self.address).hostname:
                break
            url = following
        return found

    def _get(self, name: str) -> dict[str, Any] | None:
        answer = self._ask("GET", f"{self.address}/secrets/{quote(name)}")
        if answer.status == 404:
            return None
        if answer.status != 200 or not isinstance(answer.body, dict):
            raise failed(self.name, self._error(answer))
        return answer.body

    @staticmethod
    def _fields(found: dict[str, Any]) -> dict[str, str] | None:
        if found.get("contentType") != JSON_TYPE:
            return None
        try:
            value = json.loads(str(found.get("value") or ""))
        except ValueError:
            return None
        return {str(key): str(one) for key, one in value.items()} if isinstance(value, dict) else None

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        result = []
        for one in self._secrets(environment):
            tags = one.get("tags") or {}
            carried = frozenset(secret_keys.found_in(str(tags.get("flowyard") or "")))
            if wanted is not None and not carried & wanted:
                continue
            inner = one["name"][len(self.prefixes[environment]):]
            fields = self._fields(self._get(one["name"]) or {}) if one.get("contentType") == JSON_TYPE else None
            refs = [f"{inner}#{key}" for key in fields] if fields is not None else [inner]
            result += [Secret(ref, carried, self._own(tags)) for ref in refs]
        return sorted(result, key=lambda secret: secret.ref)

    def read(self, environment: str, ref: str) -> tuple[str, frozenset[str]]:
        inner, hashed, key = ref.partition("#")
        found = self._get(self._name(environment, inner))
        fields = self._fields(found or {}) if hashed else None
        if found is None or (hashed and (fields is None or key not in fields)):
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        value = fields[key] if hashed and fields is not None else str(found.get("value") or "")
        return value, frozenset(secret_keys.found_in(str((found.get("tags") or {}).get("flowyard") or "")))

    def _put(self, name: str, values: dict[str, str], keys: set[str], mark: str) -> None:
        answer = self._ask("PUT", f"{self.address}/secrets/{quote(name)}",
                           {"value": json.dumps(values), "contentType": JSON_TYPE,
                            "tags": {"flowyard": " ".join(sorted(keys))[:256], "flowyard_own": mark}})
        if answer.status != 200:
            raise failed(self.name, self._error(answer))

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        name = self._name(environment, mark)
        found = self._get(name)
        if found is not None and self._own(found.get("tags") or {}) != mark:
            raise StoreFailed(NOT_OURS, secret=name, name=self.name)
        self._put(name, values, keys, mark)
        return {field: f"{mark}#{field}" for field in values}

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        name = self._name(environment, mark)
        found = self._get(name)
        if found is not None and self._own(found.get("tags") or {}) == mark:
            self._put(name, self._fields(found) or {}, keys, mark)  # a new version with the new keys

    def delete_own(self, environment: str, mark: str) -> None:
        name = self._name(environment, mark)
        found = self._get(name)
        if found is not None and self._own(found.get("tags") or {}) == mark:
            answer = self._ask("DELETE", f"{self.address}/secrets/{quote(name)}")
            if answer.status not in (200, 204, 404):
                raise failed(self.name, self._error(answer))

    def test(self) -> None:
        with step(SIGNING_IN):
            self._token(again=True)
        for environment, key in (("production", READING_PRODUCTION), ("uat", READING_UAT)):
            with step(key, where=self.prefixes[environment]):
                self._secrets(environment)
