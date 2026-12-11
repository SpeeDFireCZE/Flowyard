# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 80 (the owner, 11. 12. 2026): HTTP Request sends a form without a file (urlencoded), puts a Secret credential
where {{ secret }} stands (only to its hosts, never in the run's records), and may skip the check of the server's
certificate (off: a self-signed server is refused)."""
from __future__ import annotations

import datetime
import ipaddress
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest

from flowyard.credentials.runtime import Values
from flowyard.engine import walk
from flowyard.engine.expressions import SECRET_MARK
from flowyard.nodes import http_secret
from tests._engine import context, definition, edge, node

SEEN: list[dict] = []
SECRET = "pfx-password-of-a-test"


class _Echo(BaseHTTPRequestHandler):
    def _seen(self, body: bytes) -> None:
        SEEN.append({"path": self.path, "type": self.headers.get("Content-Type"), "body": body.decode(),
                     "headers": {key.lower(): value for key, value in self.headers.items()}})
        answer = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)

    other = ""  # the echo on another host (127.0.0.2): where a redirect goes

    def do_GET(self):  # noqa: N802 - the name http.server calls
        self._seen(b"")

    def do_POST(self):  # noqa: N802
        content = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/away"):  # sends the call on, body and headers again, to another host
            SEEN.append({"path": self.path, "away": True})
            self.send_response(307)
            self.send_header("Location", f"{_Echo.other}/caught")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._seen(content)

    def log_message(self, *_args):
        return


def _serve(wrap=None, host="127.0.0.1"):
    httpd = ThreadingHTTPServer((host, 0), _Echo)
    if wrap:
        httpd.socket = wrap(httpd.socket)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


@pytest.fixture(scope="module")
def server():
    httpd, other = _serve(), _serve(host="127.0.0.2")
    _Echo.other = f"http://127.0.0.2:{other.server_address[1]}"
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    for one in (httpd, other):
        one.shutdown()
        one.server_close()


@pytest.fixture(scope="module")
def tls_server(tmp_path_factory):
    """A server with a certificate of its own (self-signed), as a server of the owner's own network has."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=1))
                   .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                                  critical=False).sign(key, hashes.SHA256()))
    folder = tmp_path_factory.mktemp("tls")
    (folder / "cert.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
    served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    served.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    httpd = _serve(lambda sock: served.wrap_socket(sock, server_side=True))
    yield f"https://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(params, credentials=None, values=None, first=None):
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       dict(node("h", "httpRequest", "Call", params, 200), credentials=credentials or {})],
                      [edge("m", "h")])
    records = []
    outcome = walk.run(flow, start_node_id="m", first_items=first or [{"json": {"who": "ada"}}],
                       context=context(allowed_hosts=["127.0.0.1", "127.0.0.2"], credential=lambda chosen: values),
                       on_step=records.append)
    return outcome, records[-1]


def test_a_form_without_a_file_goes_urlencoded(server):  # Review Focus 2
    outcome, _record = call({"url": server + "/token", "method": "POST", "send_as": "form",
                             "body": {"grant_type": "client_credentials", "who": "{{ json.who }}"}})
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert SEEN[-1]["type"] == "application/x-www-form-urlencoded"
    assert parse_qs(SEEN[-1]["body"]) == {"grant_type": ["client_credentials"], "who": ["ada"]}


def test_the_certificate_is_checked_unless_told_otherwise(tls_server):  # Review Focus 1
    outcome, _record = call({"url": tls_server + "/x"})
    assert outcome.status == "error" and SEEN == []
    outcome, record = call({"url": tls_server + "/x", "ignore_certificate": True})
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert record.outputs["main"][0]["json"]["body"] == {"ok": True}


def _secret(hosts=("127.0.0.1",)):
    return Values({"secret": SECRET}, list(hosts), "secret", "PFX password")


def test_the_secret_goes_where_it_stands_and_never_into_the_record(server):
    outcome, record = call({"url": server + "/import?key={{ secret }}", "method": "POST",
                            "headers": [{"name": "X-Pass", "value": "{{ secret }}"}],
                            "body": {"pwd": "{{ secret }}", "who": "{{ json.who }}", "deep": ["{{ secret }}"]}},
                           credentials={"secret": 9}, values=_secret())
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert json.loads(SEEN[-1]["body"]) == {"pwd": SECRET, "who": "ada", "deep": [SECRET]}
    assert SEEN[-1]["headers"]["x-pass"] == SECRET and SEEN[-1]["path"].endswith(f"key={SECRET}")
    assert SECRET not in json.dumps(record.__dict__, default=str)


def test_the_secret_goes_only_to_its_hosts_and_only_when_chosen(server):
    outcome, record = call({"url": server + "/x", "method": "POST", "body": {"pwd": "{{ secret }}"}},
                           credentials={"secret": 9}, values=_secret(("vault.example.com",)))
    assert outcome.status == "error" and SEEN == [] and SECRET not in json.dumps(record.error)
    outcome, record = call({"url": server + "/x", "method": "POST", "body": {"pwd": "{{ secret }}"}})
    assert (outcome.status, record.error["message"]) == ("error", http_secret.NO_SECRET) and SEEN == []


def test_elsewhere_secret_is_only_its_mark():
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("s", "set", "Shape", {"fields": [{"name": "said", "value": "{{ secret }}"}]})],
                      [edge("m", "s")])
    records = []
    walk.run(flow, start_node_id="m", first_items=[{"json": {}}], context=context(), on_step=records.append)
    assert records[-1].outputs["main"][0]["json"]["said"] == SECRET_MARK



def test_the_secret_never_follows_a_redirect_to_another_host(server):  # code review of 1.2.0, important 1
    outcome, record = call({"url": server + "/away", "method": "POST",
                            "headers": [{"name": "X-Pass", "value": "{{ secret }}"}], "body": {"pwd": "{{ secret }}"}},
                           credentials={"secret": 9}, values=_secret())
    assert outcome.status == "error" and record.error["message"] == http_secret.REDIRECTED
    assert [one.get("path") for one in SEEN] == ["/away"]  # the other host got nothing
    assert SECRET not in json.dumps(record.error)


def test_the_secret_goes_only_where_the_workflow_wrote_it(server):  # code review of 1.2.0, I2; security review, 2
    # the mark any expression elsewhere gives (a Set step, the preview) is no key: an item's data that carries it,
    # from a webhook or a form, is sent as it is; the step's own {{ secret }} has a mark of its own call
    outcome, _record = call({"url": server + "/x", "method": "POST",
                             "body": {"comment": "{{ json.who }}", "pwd": "{{ secret }}"}},
                            credentials={"secret": 9}, values=_secret(),
                            first=[{"json": {"who": f"{SECRET_MARK} ⟦secret⟧"}}])
    assert outcome.status == "success", (outcome.error_message, outcome.error_values)
    assert json.loads(SEEN[-1]["body"]) == {"comment": f"{SECRET_MARK} ⟦secret⟧", "pwd": SECRET}


def test_the_secret_never_stands_in_an_address_s_path(server):  # security review of 1.2.0, 1
    # a file named after the address's last part would carry it out to whoever reads the run
    for url in (server + "/x/{{ secret }}", "http://{{ secret }}@127.0.0.1/x"):
        outcome, record = call({"url": url, "response": "file", "fail_on_status": False},
                               credentials={"secret": 9}, values=_secret())
        assert (outcome.status, record.error["message"]) == ("error", http_secret.NOT_IN_PATH) and SEEN == []
    outcome, _record = call({"url": server + "/x?key={{ secret }}"}, credentials={"secret": 9}, values=_secret())
    assert outcome.status == "success" and SEEN[-1]["path"] == f"/x?key={SECRET}"


def test_a_form_with_a_file_writes_its_fields_as_one_without(server):  # code review of 1.2.0, small 3
    import io

    from tests._engine import MemoryFiles

    files = MemoryFiles()
    ref = files.save(io.BytesIO(b"pfx"), "cert.pfx", "application/x-pkcs12")
    SEEN.clear()
    flow = definition([node("m", "manualTrigger", "Start"),
                       node("h", "httpRequest", "Call", {"url": server + "/up", "method": "POST", "send_as": "form",
                                                         "send_file": "doc", "body": {"flag": True, "n": 2}}, 200)],
                      [edge("m", "h")])
    walk.run(flow, start_node_id="m", first_items=[{"json": {}, "binary": {"doc": ref.to_json()}}],
             context=context(allowed_hosts=["127.0.0.1"], files=files), on_step=lambda record: None)
    body = SEEN[-1]["body"]
    assert 'name="flag"\r\n\r\ntrue\r\n' in body and 'name="n"\r\n\r\n2\r\n' in body
