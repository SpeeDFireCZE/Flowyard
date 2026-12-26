# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plan 77, task 1 (the owner, 11. 12. 2026: backups in the cloud): a place keeps files (put, list, get, delete) and is
tried by Test; WebDAV (ownCloud, OpenCloud, Nextcloud) against a server of the test; a backup encrypted with a password
streams and opens only with it."""
from __future__ import annotations

import base64
import threading
from datetime import UTC, datetime
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flowyard import backup_places
from flowyard.backup_places import PlaceFailed, azure, crypt, webdav

USER, PASSWORD = "flowyard", "app-password-of-the-test"


class _Dav(BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}
    seen: list[str] = []

    def _allowed(self) -> bool:
        wanted = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if self.headers.get("Authorization") != wanted:
            self.send_response(401)
            self.end_headers()
            return False
        return True

    def _name(self) -> str:
        return self.path.split("/backups/", 1)[1] if "/backups/" in self.path else ""

    def do_PUT(self):  # noqa: N802
        if self._allowed():
            length = int(self.headers["Content-Length"])
            _Dav.files[self._name()] = self.rfile.read(length)
            _Dav.seen.append(f"PUT {self._name()} {length}")
            self.send_response(201)
            self.end_headers()

    def do_GET(self):  # noqa: N802
        if self._allowed():
            data = _Dav.files.get(self._name())
            self.send_response(200 if data is not None else 404)
            self.send_header("Content-Length", str(len(data or b"")))
            self.end_headers()
            self.wfile.write(data or b"")

    def do_DELETE(self):  # noqa: N802
        if self._allowed():
            found = _Dav.files.pop(self._name(), None)
            self.send_response(204 if found is not None else 404)
            self.end_headers()

    def do_PROPFIND(self):  # noqa: N802
        if not self._allowed():
            return
        stamp = format_datetime(datetime(2026, 12, 11, 8, 0, tzinfo=UTC), usegmt=True)
        answers = "".join(
            f"<d:response><d:href>/remote.php/dav/files/flowyard/backups/{name}</d:href><d:propstat><d:prop>"
            f"<d:getcontentlength>{len(data)}</d:getcontentlength><d:getlastmodified>{stamp}</d:getlastmodified>"
            "</d:prop></d:propstat></d:response>" for name, data in _Dav.files.items())
        body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:"><d:response>'
                "<d:href>/remote.php/dav/files/flowyard/backups/</d:href></d:response>"
                f"{answers}</d:multistatus>").encode()
        self.send_response(207)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        return


@pytest.fixture
def dav():
    _Dav.files, _Dav.seen = {}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Dav)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/remote.php/dav/files/flowyard/backups/"
    server.shutdown()
    server.server_close()


def test_webdav_keeps_lists_gives_and_deletes(dav, tmp_path):
    place = webdav.WebDav(dav, USER, PASSWORD)
    source = tmp_path / "flowyard-20261211-080000.sqlite"
    source.write_bytes(b"x" * 300_000)
    place.put(source, source.name)
    assert _Dav.seen == [f"PUT {source.name} 300000"]
    [found] = place.files()
    assert (found.name, found.size, found.modified.year) == (source.name, 300_000, 2026)
    back = tmp_path / "back"
    place.get(source.name, back)
    assert back.read_bytes() == source.read_bytes()
    place.delete(source.name)
    assert place.files() == []


def test_test_writes_and_deletes_and_a_refusal_never_says_the_password(dav):
    backup_places.test(webdav.WebDav(dav, USER, PASSWORD))
    assert _Dav.files == {} and len(_Dav.seen) == 1
    with pytest.raises(backup_places.PlaceFailed) as refused:
        backup_places.test(webdav.WebDav(dav, USER, "wrong-password-of-the-test"))
    assert "401" in str(refused.value.values) and "wrong-password" not in str(refused.value.values)


def test_an_encrypted_backup_opens_only_with_its_password(tmp_path):
    source = tmp_path / "plain"
    source.write_bytes(bytes(range(256)) * 5000)
    sealed, opened = tmp_path / "sealed", tmp_path / "opened"
    crypt.encrypt(source, sealed, "correct horse")
    assert crypt.is_encrypted(sealed) and not crypt.is_encrypted(source)
    assert source.read_bytes() not in sealed.read_bytes()
    crypt.decrypt(sealed, opened, "correct horse")
    assert opened.read_bytes() == source.read_bytes()
    with pytest.raises(backup_places.PlaceFailed) as wrong:
        crypt.decrypt(sealed, tmp_path / "never", "wrong")
    assert wrong.value.message == crypt.WRONG_PASSWORD and not (tmp_path / "never").exists()


# Plan 77, task 2: S3 and the compatible ones (MinIO, Wasabi, Ceph): signed (Signature Version 4, the body unsigned so a
# large backup streams), listed by ListObjectsV2 in pages.
ACCESS, SECRET = "access-of-the-backups-test", "secret-of-the-backups-test"


class _S3(BaseHTTPRequestHandler):
    objects: dict[str, bytes] = {}
    page = 1000

    def _signed(self) -> bool:
        from urllib.parse import urlsplit

        from flowyard.secrets import aws

        given = self.headers.get("Authorization", "")
        names = given.split("SignedHeaders=")[1].split(",")[0].split(";") if "SignedHeaders=" in given else []
        headers = {name: self.headers.get(name, "") for name in names}
        parts = urlsplit(self.path)
        query = "&".join(sorted(parts.query.split("&"))) if parts.query else ""
        wanted = aws.sign(self.command, parts.path, query, headers, b"", region="eu-test-1",
                          service="s3", access_key=ACCESS, secret_key=SECRET, amz_date=headers.get("x-amz-date", ""),
                          payload_hash=headers.get("x-amz-content-sha256"))
        if given != wanted:
            self._answer(403, b"<Error><Code>SignatureDoesNotMatch</Code></Error>")
            return False
        return True

    def _answer(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _key(self):
        from urllib.parse import unquote, urlsplit

        return unquote(urlsplit(self.path).path).split("/bucket/", 1)[1]

    def do_PUT(self):  # noqa: N802
        if self._signed():
            _S3.objects[self._key()] = self.rfile.read(int(self.headers["Content-Length"]))
            self._answer(200)

    def do_DELETE(self):  # noqa: N802
        if self._signed():
            _S3.objects.pop(self._key(), None)
            self._answer(204)

    def do_GET(self):  # noqa: N802
        from urllib.parse import parse_qs, urlsplit

        if not self._signed():
            return
        query = parse_qs(urlsplit(self.path).query)
        if "list-type" not in query:
            found = _S3.objects.get(self._key())
            self._answer(200 if found is not None else 404, found or b"")
            return
        prefix, start = query.get("prefix", [""])[0], int(query.get("continuation-token", ["0"])[0])
        keys = sorted(key for key in _S3.objects if key.startswith(prefix))
        shown = keys[start:start + _S3.page]
        more = start + _S3.page < len(keys)
        body = ('<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                + "".join(f"<Contents><Key>{key}</Key><Size>{len(_S3.objects[key])}</Size>"
                          "<LastModified>2026-12-11T08:00:00.000Z</LastModified></Contents>" for key in shown)
                + f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"
                + (f"<NextContinuationToken>{start + _S3.page}</NextContinuationToken>" if more else "")
                + "</ListBucketResult>").encode()
        self._answer(200, body)

    def log_message(self, *_args):
        return


@pytest.fixture
def s3_server():
    _S3.objects, _S3.page = {}, 1000
    server = ThreadingHTTPServer(("127.0.0.1", 0), _S3)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_s3_keeps_lists_in_pages_gives_and_deletes(s3_server, tmp_path):
    from flowyard.backup_places import s3

    place = s3.S3(s3_server, "eu-test-1", "bucket", "flowyard/prod", ACCESS, SECRET, path_style=True)
    source = tmp_path / "flowyard-20261211-080000.pgdump"
    source.write_bytes(b"y" * 200_000)
    place.put(source, source.name)
    assert list(_S3.objects) == ["flowyard/prod/flowyard-20261211-080000.pgdump"]
    _S3.objects["flowyard/prod/flowyard-20261210-080000.pgdump"] = b"older"
    _S3.objects["elsewhere/not-ours.txt"] = b"x"
    _S3.page = 1  # pages of one
    assert sorted((one.name, one.size) for one in place.files()) == [
        ("flowyard-20261210-080000.pgdump", 5), (source.name, 200_000)]
    back = tmp_path / "back"
    place.get(source.name, back)
    assert back.read_bytes() == source.read_bytes()
    place.delete(source.name)
    assert source.name not in {one.name for one in place.files()}


def test_a_server_that_repeats_the_request_shows_no_password(tmp_path):
    """What it says goes into the notifications, too: to a chat, or a topic anybody may read."""
    from tests.fakes.http import Handler, serving

    class Repeats(Handler):
        def do_PUT(self):  # noqa: N802
            said = f"{self.command} {self.path} {self.headers.get('Authorization')}"
            self.answer(500, f"{said}{' pass &amp; word/1' if self.path.startswith('/dav') else ''}".encode(), "text/plain")

    sas = "sv=2024-01-01&sr=c&sig=q1W%2FeR2%2BtY3s3cret%3D&se=2027-01-01"
    path = tmp_path / "x.fyb"
    path.write_bytes(b"x")
    with serving(Repeats) as address:
        for place in (webdav.WebDav(f"http://{address}/dav", "ada", "pass & word/1"),
                      azure.Azure("acme", "backups", "", sas=sas, endpoint=f"http://{address}/acme")):
            with pytest.raises(PlaceFailed) as failed:
                place.put(path, "x.fyb")
            said = failed.value.values["detail"]
            assert "PUT /" in said and "••••" in said
            assert not [one for one in ("word", base64.b64encode(b"ada:pass & word/1").decode(), "s3cret") if one in said], said


def test_s3_with_a_wrong_secret_says_so_without_it(s3_server):
    from flowyard.backup_places import s3

    with pytest.raises(backup_places.PlaceFailed) as refused:
        backup_places.test(s3.S3(s3_server, "eu-test-1", "bucket", "", ACCESS, "wrong-secret-of-the-test",
                                 path_style=True))
    assert "403" in str(refused.value.values) and "wrong-secret" not in str(refused.value.values)


def test_s3_takes_at_most_5_gb_a_backup(tmp_path, monkeypatch):
    from flowyard.backup_places import s3

    monkeypatch.setattr(s3, "MOST", 10)
    big = tmp_path / "flowyard-big.pgdump"
    big.write_bytes(b"z" * 11)
    with pytest.raises(backup_places.PlaceFailed) as refused:
        s3.S3("http://127.0.0.1:9", "eu-test-1", "bucket", "", ACCESS, SECRET, path_style=True).put(big, big.name)
    assert refused.value.message == s3.TOO_LARGE


# Plan 77, task 3: Azure Blob, by the account's key (Shared Key) or a SAS token; listed in pages by its marker.
ACCOUNT, KEY = "flowyardtest", base64.b64encode(b"key-of-the-azure-test-0123456789").decode()


class _Blob(BaseHTTPRequestHandler):
    blobs: dict[str, bytes] = {}
    page = 1000
    sas = ""

    def _allowed(self) -> bool:
        from urllib.parse import urlsplit

        from flowyard.backup_places import azure

        if _Blob.sas:
            ok = urlsplit(self.path).query.endswith(_Blob.sas)
        else:
            headers = {name.lower(): value for name, value in self.headers.items()}
            ok = headers.get("authorization") == azure.shared_key(ACCOUNT, KEY, self.command, self.path, headers)
        if not ok:
            self._answer(403, b"<Error><Code>AuthenticationFailed</Code></Error>")
        return ok

    def _answer(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _name(self):
        from urllib.parse import unquote, urlsplit

        return unquote(urlsplit(self.path).path).split("/box/", 1)[1]

    def do_PUT(self):  # noqa: N802
        if self._allowed():
            assert self.headers["x-ms-blob-type"] == "BlockBlob"
            _Blob.blobs[self._name()] = self.rfile.read(int(self.headers["Content-Length"]))
            self._answer(201)

    def do_DELETE(self):  # noqa: N802
        if self._allowed():
            _Blob.blobs.pop(self._name(), None)
            self._answer(202)

    def do_GET(self):  # noqa: N802
        from urllib.parse import parse_qs, urlsplit

        if not self._allowed():
            return
        query = parse_qs(urlsplit(self.path).query)
        if query.get("comp") != ["list"]:
            found = _Blob.blobs.get(self._name())
            self._answer(200 if found is not None else 404, found or b"")
            return
        prefix, start = query.get("prefix", [""])[0], int(query.get("marker", ["0"])[0])
        names = sorted(name for name in _Blob.blobs if name.startswith(prefix))
        shown = names[start:start + _Blob.page]
        more = start + _Blob.page < len(names)
        body = ('<?xml version="1.0"?><EnumerationResults><Blobs>'
                + "".join(f"<Blob><Name>{name}</Name><Properties><Content-Length>{len(_Blob.blobs[name])}"
                          "</Content-Length><Last-Modified>Thu, 11 Dec 2026 08:00:00 GMT</Last-Modified></Properties>"
                          "</Blob>" for name in shown)
                + f"</Blobs><NextMarker>{start + _Blob.page if more else ''}</NextMarker></EnumerationResults>").encode()
        self._answer(200, body)

    def log_message(self, *_args):
        return


@pytest.fixture
def blob_server():
    _Blob.blobs, _Blob.page, _Blob.sas = {}, 1000, ""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Blob)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/{ACCOUNT}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("sas", ["", "sv=2024-11-04&ss=b&sig=signature-of-the-test"])
def test_azure_keeps_lists_in_pages_gives_and_deletes(blob_server, tmp_path, sas):
    from flowyard.backup_places import azure

    _Blob.sas = sas
    place = azure.Azure(ACCOUNT, "box", "flowyard", key="" if sas else KEY, sas=("?" + sas) if sas else "",
                        endpoint=blob_server)
    source = tmp_path / "flowyard-20261211-080000.sqlite"
    source.write_bytes(b"w" * 150_000)
    place.put(source, source.name)
    assert list(_Blob.blobs) == [f"flowyard/{source.name}"]
    _Blob.blobs["flowyard/flowyard-20261210-080000.sqlite"] = b"old"
    _Blob.page = 1
    assert sorted((one.name, one.size) for one in place.files()) == [
        ("flowyard-20261210-080000.sqlite", 3), (source.name, 150_000)]
    back = tmp_path / "back"
    place.get(source.name, back)
    assert back.read_bytes() == source.read_bytes()
    place.delete(source.name)
    assert source.name not in {one.name for one in place.files()}


def test_azure_with_a_wrong_key_says_so_without_it(blob_server):
    from flowyard.backup_places import azure

    wrong = base64.b64encode(b"wrong-key-of-the-azure-test-0000").decode()
    with pytest.raises(backup_places.PlaceFailed) as refused:
        backup_places.test(azure.Azure(ACCOUNT, "box", "", key=wrong, endpoint=blob_server))
    assert "403" in str(refused.value.values) and wrong not in str(refused.value.values)
