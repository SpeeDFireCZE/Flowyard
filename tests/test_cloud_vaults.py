# SPDX-License-Identifier: AGPL-3.0-or-later
"""AWS Secrets Manager and Azure Key Vault as secret stores (plan 46; the owner chose both on 4. 12.): their clients
against fakes of the services (what each request carried), AWS's Signature Version 4 against AWS's own example, and
the connection's form."""
from __future__ import annotations

import json

import pytest

from flowyard.net.client import Answer
from flowyard.projects import Invalid
from flowyard.secrets import aws, azure, base, connections
from flowyard.secrets.base import StoreFailed


def test_signature_version_4_matches_aws_s_example():
    """AWS's documented example (IAM ListUsers, 30. 8. 2015) gives this signature."""
    headers = {"content-type": "application/x-www-form-urlencoded; charset=utf-8", "host": "iam.amazonaws.com",
               "x-amz-date": "20150830T123600Z"}
    found = aws.sign("GET", "/", "Action=ListUsers&Version=2010-05-08", headers, b"",
                     region="us-east-1", service="iam", access_key="AKIDEXAMPLE",
                     secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY", amz_date="20150830T123600Z")
    assert found.endswith("Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7")
    assert "Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request" in found


class FakeAws:
    """Secrets Manager in memory: name -> {value, tags}."""

    def __init__(self):
        self.secrets, self.seen = {}, []

    def __call__(self, name, method, url, *, headers, content=None, **_rest):
        target = dict(headers)["x-amz-target"].split(".", 1)[1]
        body = json.loads(content)
        self.seen.append((target, dict(headers)))
        if not dict(headers)["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA1/"):
            return Answer(400, {}, {"__type": "UnrecognizedClientException", "message": "bad key"})
        if target == "ListSecrets":
            prefix = (body.get("Filters") or [{"Values": [""]}])[0]["Values"][0]
            return Answer(200, {}, {"SecretList": [{"Name": key, "Tags": [{"Key": k, "Value": v} for k, v in
                                                                         found["tags"].items()]}
                                                   for key, found in self.secrets.items() if key.startswith(prefix)]})
        found = self.secrets.get(body.get("SecretId") or body.get("Name"))
        if target == "CreateSecret":
            self.secrets[body["Name"]] = {"value": body["SecretString"],
                                          "tags": {one["Key"]: one["Value"] for one in body["Tags"]}}
            return Answer(200, {}, {})
        if found is None:
            return Answer(400, {}, {"__type": "ResourceNotFoundException", "message": "none"})
        if target == "GetSecretValue":
            return Answer(200, {}, {"SecretString": found["value"]})
        if target == "DescribeSecret":
            return Answer(200, {}, {"Tags": [{"Key": k, "Value": v} for k, v in found["tags"].items()]})
        if target == "PutSecretValue":
            found["value"] = body["SecretString"]
        elif target == "TagResource":
            found["tags"].update({one["Key"]: one["Value"] for one in body["Tags"]})
        elif target == "DeleteSecret":
            del self.secrets[body["SecretId"]]
        return Answer(200, {}, {})


@pytest.fixture
def fake_aws(monkeypatch):
    fake = FakeAws()
    monkeypatch.setattr(base, "call", fake)
    return fake


def aws_client(**settings):
    return aws.Aws("Cloud", {"aws_region": "eu-central-1", "aws_access_key_id": "AKIA1", **settings},
                   {"aws_secret_access_key": "s3cret"})


def test_aws_lists_reads_and_keeps_its_own(fake_aws):
    fake_aws.secrets["flowyard/production/api"] = {"value": json.dumps({"token": "t0k"}), "tags": {"flowyard": "fyk_p1"}}
    fake_aws.secrets["flowyard/production/plain"] = {"value": "just text", "tags": {}}
    fake_aws.secrets["elsewhere/x"] = {"value": "no", "tags": {}}
    client = aws_client()
    assert [one.ref for one in client.list("production")] == ["api#token", "plain"]
    assert client.read("production", "api#token").value == "t0k" and client.read("production", "plain").value == "just text"
    refs = client.put_own("production", "abc123", "Cred", {"password": "pw"}, {"fyk_p1"})
    assert refs == {"password": "abc123#password"} and client.read("production", "abc123#password").value == "pw"
    client.put_own("production", "abc123", "Cred", {"password": "pw2"}, {"fyk_p1"})
    assert client.read("production", "abc123#password").value == "pw2"
    with pytest.raises(StoreFailed):
        client.put_own("production", "api", "Cred", {"x": "y"}, set())  # not Flowyard's
    client.delete_own("production", "abc123")
    assert "flowyard/production/abc123" not in fake_aws.secrets
    with pytest.raises(StoreFailed) as gone:
        client.read("production", "nothing#here")
    assert gone.value.message.startswith("The secret")
    assert fake_aws.seen[0][1]["content-type"] == "application/x-amz-json-1.1"


def test_aws_test_says_a_bad_key_in_words(fake_aws):
    with pytest.raises(StoreFailed) as refused:
        aws.Aws("Cloud", {"aws_region": "eu-central-1", "aws_access_key_id": "AKIA-other"},
                {"aws_secret_access_key": "x"}).test()
    assert "refused" in refused.value.message


class FakeAzure:
    def __init__(self):
        self.secrets, self.logins = {}, 0

    def __call__(self, name, method, url, *, headers, json_body=None, data=None, **_rest):
        if "login.microsoftonline.com" in url:
            self.logins += 1
            ok = data["client_secret"] == "az-secret" and data["scope"] == azure.SCOPE
            return Answer(200, {}, {"access_token": "az-token", "expires_in": 3600}) if ok \
                else Answer(401, {}, {"error": "invalid_client", "error_description": "bad secret"})
        assert dict(headers)["Authorization"] == "Bearer az-token" and "api-version=7.4" in url
        path = url.split("vault.azure.net", 1)[1].split("?", 1)[0]
        if path == "/secrets":
            return Answer(200, {}, {"value": [{"id": f"https://v.vault.azure.net/secrets/{key}",
                                               "tags": found["tags"], "contentType": found.get("contentType")}
                                              for key, found in self.secrets.items()]})
        key = path.rsplit("/", 1)[1]
        if method == "PUT":
            self.secrets[key] = {"value": json_body["value"], "contentType": json_body["contentType"],
                                 "tags": json_body["tags"]}
            return Answer(200, {}, {})
        if key not in self.secrets:
            return Answer(404, {}, {"error": {"code": "SecretNotFound", "message": "none"}})
        if method == "DELETE":
            del self.secrets[key]
            return Answer(200, {}, {})
        return Answer(200, {}, {**self.secrets[key]})


@pytest.fixture
def fake_azure(monkeypatch):
    fake = FakeAzure()
    monkeypatch.setattr(base, "call", fake)
    base._tokens.clear()
    return fake


def azure_client(secret="az-secret"):
    return azure.Azure("Key vault", {"azure_vault_url": "https://v.vault.azure.net", "azure_tenant_id": "t1",
                                     "azure_client_id": "c1"}, {"azure_client_secret": secret})


def test_azure_lists_reads_and_keeps_its_own(fake_azure):
    fake_azure.secrets["flowyard-production-api"] = {"value": json.dumps({"token": "t0k"}), "contentType": azure.JSON_TYPE,
                                                     "tags": {"flowyard": "fyk_p1"}}
    fake_azure.secrets["flowyard-production-plain"] = {"value": "text", "contentType": None, "tags": {}}
    fake_azure.secrets["other"] = {"value": "no", "contentType": None, "tags": {}}
    client = azure_client()
    assert [one.ref for one in client.list("production")] == ["api#token", "plain"]
    assert client.read("production", "api#token").value == "t0k" and client.read("production", "plain").value == "text"
    assert client.put_own("production", "abc123", "Cred", {"password": "pw"}, {"fyk_p1"}) == \
        {"password": "abc123#password"}
    assert client.read("production", "abc123#password").value == "pw"
    client.rekey_own("production", "abc123", {"fyk_p2"})
    assert fake_azure.secrets["flowyard-production-abc123"]["tags"]["flowyard"] == "fyk_p2"
    client.delete_own("production", "abc123")
    assert "flowyard-production-abc123" not in fake_azure.secrets
    assert fake_azure.logins == 1  # the token kept
    with pytest.raises(StoreFailed):
        client.read("production", "bad name!")


def test_azure_test_says_a_bad_secret_in_words(fake_azure):
    with pytest.raises(StoreFailed) as refused:
        azure_client("wrong").test()
    assert "bad secret" in str(refused.value.values.get("detail"))


def test_the_form_checks_the_new_kinds(client, owner):
    from tests.conftest import OWNER_EMAIL  # noqa: F401 - the owner fixture signs nobody in

    with client.app.state.database.session() as db:
        actor = db.merge(owner[0])
        box = client.app.state.secret_box
        with pytest.raises(Invalid) as refused:
            connections.create(db, actor, box, name="Cloud", kind="aws",
                               values={"aws_region": "Europe", "aws_access_key_id": "AKIA1",
                                       "aws_production_prefix": "x/", "aws_uat_prefix": "x/uat"})
        fields = {problem.field for problem in refused.value.problems}
        assert fields >= {"aws_region", "aws_secret_access_key", "aws_uat_prefix"}
        made = connections.create(db, actor, box, name="Cloud", kind="azure",
                                  values={"azure_vault_url": "https://v.vault.azure.net", "azure_tenant_id": "t",
                                          "azure_client_id": "c", "azure_client_secret": "s"})
        assert isinstance(connections.client(box, made), azure.Azure)
        assert made.settings["azure_production_prefix"] == "flowyard-production-"
