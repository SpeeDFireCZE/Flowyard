# SPDX-License-Identifier: AGPL-3.0-or-later
"""A client of AWS Secrets Manager (plan 46; the owner chose it on 4. 12.): an IAM access key (signed with Signature
Version 4, written here), a region, a name prefix for production and one for UAT. A secret is a name under the
prefix; its value a JSON object (a credential names one key as `<name>#<key>`) or a text (named `<name>`). Its keys of
projects and workflows are its tag `flowyard`; Flowyard's own secret of a credential is `<prefix><mark>` with the tag
`flowyard_own` (the mark of its placing), its fields as the keys of its JSON."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

from . import keys as secret_keys
from .base import (BAD_REF, GONE, MARK, NOT_OURS, PART, READING_PRODUCTION, READING_UAT, SIGNING_IN, Secret,
                   StoreFailed, call, failed, step)

SERVICE = "secretsmanager"
MAX_PAGES = 50


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def sign(method: str, host: str, path: str, query: str, headers: dict[str, str], body: bytes, *, region: str,
         service: str, access_key: str, secret_key: str, amz_date: str, payload_hash: str | None = None) -> str:
    """The Authorization header of Signature Version 4 for a request whose `headers` (names in lower case) are all
    signed; `amz_date` is YYYYMMDDTHHMMSSZ; `payload_hash`: the body's hash as sent (S3's UNSIGNED-PAYLOAD for a body
    streamed: plan 77), else the hash of `body`."""
    names = sorted(headers)
    canonical = "\n".join([method, path or "/", query,
                           "".join(f"{name}:{' '.join(headers[name].split())}\n" for name in names),
                           ";".join(names), payload_hash or hashlib.sha256(body).hexdigest()])
    day = amz_date[:8]
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(f"AWS4{secret_key}".encode(), day), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return (f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={';'.join(names)}, "
            f"Signature={signature}")


class Aws:
    def __init__(self, name: str, settings: dict[str, Any], secret: dict[str, str]) -> None:
        self.name = name
        self.region = str(settings.get("aws_region") or "")
        self.prefixes = {"production": str(settings.get("aws_production_prefix") or "flowyard/production/"),
                         "uat": str(settings.get("aws_uat_prefix") or "flowyard/uat/")}
        self.access_key = str(settings.get("aws_access_key_id") or "")
        self.secret_key = secret.get("aws_secret_access_key", "")

    def _ask(self, action: str, body: dict[str, Any], *, expected: tuple[int, ...] = (200,)) -> Any:
        host = f"{SERVICE}.{self.region}.amazonaws.com"
        content = json.dumps(body).encode()
        amz_date = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        headers = {"content-type": "application/x-amz-json-1.1", "host": host, "x-amz-date": amz_date,
                   "x-amz-target": f"{SERVICE}.{action}"}
        authorization = sign("POST", host, "/", "", headers, content, region=self.region, service=SERVICE,
                             access_key=self.access_key, secret_key=self.secret_key, amz_date=amz_date)
        answer = call(self.name, "POST", f"https://{host}/", content=content,
                      headers=[(name, value) for name, value in headers.items() if name != "host"]
                      + [("Authorization", authorization)])
        if answer.status not in expected:
            raise self._failed(answer)
        return answer.body if isinstance(answer.body, dict) else {}

    def _failed(self, answer: Any) -> StoreFailed:
        body = answer.body if isinstance(answer.body, dict) else {}
        kind = str(body.get("__type") or "").rpartition("#")[2]
        if kind == "ResourceNotFoundException":
            return StoreFailed(GONE, secret="?", name=self.name)
        refused = kind in ("UnrecognizedClientException", "InvalidSignatureException")
        return failed(self.name, type(answer)(status=401 if refused else answer.status, headers={},
                                              body={"message": body.get("message") or body.get("Message") or kind}))

    # --- secrets ----------------------------------------------------------------------------------------

    def _name(self, environment: str, inner: str) -> str:
        if not inner or len(inner) > 200 or not all(PART.fullmatch(part) for part in inner.split("/")):
            raise StoreFailed(BAD_REF, secret=inner[:200], name=self.name)
        return self.prefixes[environment] + inner

    @staticmethod
    def _tags(found: list[dict[str, str]] | None) -> dict[str, str]:
        return {str(one.get("Key")): str(one.get("Value") or "") for one in found or [] if isinstance(one, dict)}

    @staticmethod
    def _own(tags: dict[str, str]) -> str | None:
        own = tags.get("flowyard_own", "")
        return own if MARK.fullmatch(own) else None

    def _secrets(self, environment: str) -> list[dict[str, Any]]:
        found, token = [], None
        for _page in range(MAX_PAGES):
            body = {"Filters": [{"Key": "name", "Values": [self.prefixes[environment]]}], "MaxResults": 100,
                    **({"NextToken": token} if token else {})}
            answer = self._ask("ListSecrets", body)
            found += [one for one in answer.get("SecretList") or []
                      if str(one.get("Name") or "").startswith(self.prefixes[environment])]
            token = answer.get("NextToken")
            if not token:
                break
        return found

    def _if_there(self, action: str, name: str) -> Any:
        """The answer of `action` on the secret `name`, or None when it is not there."""
        try:
            return self._ask(action, {"SecretId": name})
        except StoreFailed as failure:
            if failure.message == GONE:
                return None
            raise

    def _value(self, name: str) -> str | None:
        value = (self._if_there("GetSecretValue", name) or {}).get("SecretString")
        return value if isinstance(value, str) else None

    @staticmethod
    def _fields(value: str | None) -> dict[str, str] | None:
        try:
            found = json.loads(value or "")
        except ValueError:
            return None
        return {str(key): str(one) for key, one in found.items()} if isinstance(found, dict) else None

    def list(self, environment: str, wanted: set[str] | None = None) -> list[Secret]:
        result = []
        for one in self._secrets(environment):
            tags = self._tags(one.get("Tags"))
            carried = frozenset(secret_keys.found_in(tags.get("flowyard", "")))
            if wanted is not None and not carried & wanted:
                continue
            inner = str(one["Name"])[len(self.prefixes[environment]):]
            fields = self._fields(self._value(str(one["Name"])))
            refs = [f"{inner}#{key}" for key in fields] if fields is not None else [inner]
            result += [Secret(ref, carried, self._own(tags)) for ref in refs]
        return sorted(result, key=lambda secret: secret.ref)

    def _described(self, name: str) -> dict[str, str] | None:
        answer = self._if_there("DescribeSecret", name)
        return None if answer is None else self._tags(answer.get("Tags"))

    def read(self, environment: str, ref: str) -> tuple[str, frozenset[str]]:
        inner, hashed, key = ref.partition("#")
        name = self._name(environment, inner)
        value = self._value(name)
        fields = self._fields(value) if hashed else None
        if value is None or (hashed and (fields is None or key not in fields)):
            raise StoreFailed(GONE, secret=ref[:200], name=self.name)
        tags = self._described(name) or {}
        return (fields[key] if hashed and fields is not None else value), \
            frozenset(secret_keys.found_in(tags.get("flowyard", "")))

    def put_own(self, environment: str, mark: str, credential: str, values: dict[str, str],
                keys: set[str], existing: dict[str, str] | None = None) -> dict[str, str]:
        name = self._name(environment, mark)
        tags = self._described(name)
        if tags is not None and self._own(tags) != mark:
            raise StoreFailed(NOT_OURS, secret=name, name=self.name)
        tagged = [{"Key": "flowyard", "Value": " ".join(sorted(keys))[:256]}, {"Key": "flowyard_own", "Value": mark}]
        if tags is None:
            self._ask("CreateSecret", {"Name": name, "SecretString": json.dumps(values), "Tags": tagged,
                                       "Description": f"Flowyard: {credential}"[:2048]})
        else:
            self._ask("PutSecretValue", {"SecretId": name, "SecretString": json.dumps(values)})
            self._ask("TagResource", {"SecretId": name, "Tags": tagged})
        return {field: f"{mark}#{field}" for field in values}

    def rekey_own(self, environment: str, mark: str, keys: set[str]) -> None:
        name = self._name(environment, mark)
        if self._own(self._described(name) or {}) == mark:
            self._ask("TagResource", {"SecretId": name, "Tags": [{"Key": "flowyard",
                                                                  "Value": " ".join(sorted(keys))[:256]}]})

    def delete_own(self, environment: str, mark: str) -> None:
        name = self._name(environment, mark)
        if self._own(self._described(name) or {}) == mark:
            self._ask("DeleteSecret", {"SecretId": name, "ForceDeleteWithoutRecovery": True})

    def test(self) -> None:
        with step(SIGNING_IN):
            self._ask("ListSecrets", {"MaxResults": 1})
        for environment, key in (("production", READING_PRODUCTION), ("uat", READING_UAT)):
            with step(key, where=self.prefixes[environment]):
                self._secrets(environment)
