"""Mock-only server transport tests; no cloud credentials or external I/O."""
from hashlib import sha256
import json
import unittest
from uuid import UUID

import httpx

from echograph.hosted_storage import HostedObjectTransport
from echograph.media_validation import MAX_FILE_BYTES
from echograph.private_storage import StorageCollisionError, StorageError


_KEY = UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
_BYTES = b"nonmusical-test-fixture"
_SIZE = len(_BYTES)
_HASH = sha256(_BYTES).hexdigest()
_CONF = {
    "project_ref": "a" * 20,
    "bucket": "recordings-private",
    "api_key": "mock-api-key",
    "bearer_token": "mock-bearer-token",
}
_BASE = "https://" + _CONF["project_ref"] + ".supabase.co/storage/v1/object"
_PATH = "/" + _CONF["bucket"] + "/" + _KEY.hex


class Stream(httpx.SyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.closed = False

    def __iter__(self):
        yield from self.chunks

    def close(self):
        self.closed = True


def response(status, *chunks, headers=None):
    return httpx.Response(status, stream=Stream(*chunks), headers=headers)


def success():
    return response(200, json.dumps({"Key": _PATH[1:]}).encode())


class HostedStorageTests(unittest.TestCase):
    def client(self, handler):
        client = HostedObjectTransport(**_CONF, transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return client

    def upload(self, client, **changes):
        args = {"object_key": _KEY, "content": _BYTES,
                "expected_size": _SIZE, "expected_sha256": _HASH}
        args.update(changes)
        return client.upload_verified(**args)

    def read(self, client, **changes):
        args = {"object_key": _KEY, "expected_size": _SIZE, "expected_sha256": _HASH}
        args.update(changes)
        return client.read_verified(**args)

    def test_upload_exact_immutable_content_and_no_overwrite(self):
        requests = []
        reply = success()

        def handle(request):
            requests.append(request)
            return reply

        self.upload(self.client(handle))
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(str(request.url), _BASE + _PATH)
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.content, _BYTES)
        self.assertEqual(request.headers["x-upsert"], "false")
        self.assertIn("no-store", request.headers["cache-control"])
        self.assertEqual(request.headers["content-type"], "audio/wav")
        self.assertEqual(request.headers["apikey"], _CONF["api_key"])
        self.assertEqual(request.headers["authorization"], "Bearer " + _CONF["bearer_token"])
        self.assertEqual(request.headers["accept-encoding"], "identity")
        self.assertEqual(request.extensions["timeout"]["read"], 5.0)
        self.assertTrue(reply.stream.closed)

    def test_read_authenticated_stream_only_after_verification(self):
        reply = response(200, _BYTES[:3], _BYTES[3:],
                         headers={"Content-Length": str(_SIZE)})

        def handle(request):
            self.assertEqual(str(request.url), _BASE + "/authenticated" + _PATH)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.content, b"")
            self.assertEqual(request.headers["cache-control"], "no-store")
            return reply

        self.assertEqual(self.read(self.client(handle)), _BYTES)
        self.assertTrue(reply.stream.closed)

    def test_invalid_configuration_before_transport(self):
        for changes in (
            {"project_ref": "https://another.example"},
            {"project_ref": "a" * 20 + "/x"},
            {"bucket": "../public"},
            {"bucket": "a?x=1"},
            {"bearer_token": "token\r\nInjected: test"},
            {"api_key": ""},
        ):
            with self.subTest(changes=tuple(changes)):
                transport = httpx.MockTransport(lambda _: self.fail("Unexpected request"))
                with self.assertRaises(StorageError):
                    HostedObjectTransport(**{**_CONF, **changes}, transport=transport)

    def test_invalid_metadata_and_upload_digest_before_request(self):
        client = self.client(lambda _: self.fail("Unexpected request"))
        for args in ({"object_key": "../danger"}, {"expected_size": True},
                     {"expected_size": MAX_FILE_BYTES + 1}, {"expected_size": 0},
                     {"expected_sha256": "invalid"}):
            with self.subTest(fields=tuple(args)):
                with self.assertRaises(StorageError):
                    self.read(client, **args)
                with self.assertRaises(StorageError):
                    self.upload(client, **args)
        with self.assertRaises(StorageError):
            self.upload(client, content=b"wrong")
        with self.assertRaises(StorageError):
            self.upload(client, expected_sha256="0" * 64)
        with self.assertRaises(StorageError):
            self.upload(client, content=bytearray(_BYTES))

    def test_collision_raises_without_delete_or_retry(self):
        for reply in (response(409), response(400, b'{"statusCode":"409"}')):
            calls = []

            def handle(request):
                calls.append(request.method)
                return reply

            with self.assertRaises(StorageCollisionError):
                self.upload(self.client(handle))
            self.assertEqual(calls, ["POST"])
            self.assertTrue(reply.stream.closed)

    def test_upload_acknowledgment_exact_and_bounded(self):
        for reply in (
            response(200, b'{"Key":"wrong-object"}'),
            response(200, b"not JSON"),
            response(200, b"x" * 4097),
            response(400, b'{"statusCode":"400","message":"private"}'),
            response(401, b"private"),
        ):
            with self.assertRaises(StorageError) as error:
                self.upload(self.client(lambda _: reply))
            self.assertNotIn("private", str(error.exception).lower())
            self.assertTrue(reply.stream.closed)

    def test_read_rejects_wrong_size_digest_encoding_or_status(self):
        for reply in (
            response(200, _BYTES + b"x"),
            response(200, _BYTES[:-1]),
            response(200, b"x" * _SIZE),
            response(200, _BYTES, headers={"Content-Encoding": "gzip"}),
            response(200, _BYTES, headers={"Content-Length": str(_SIZE + 1)}),
            response(200, _BYTES, headers=[("Content-Length", str(_SIZE)),
                                           ("Content-Length", str(_SIZE))]),
            response(206, _BYTES),
            response(404, b"object key or policy detail"),
            response(403),
        ):
            with self.assertRaises(StorageError):
                self.read(self.client(lambda _: reply))
            self.assertTrue(reply.stream.closed)

    def test_redirects_never_followed(self):
        for operation in (self.read, self.upload):
            urls = []

            def handle(request):
                urls.append(str(request.url))
                return response(307, headers={"Location": "https://foreign.example/private"})

            with self.assertRaises(StorageError):
                operation(self.client(handle))
            self.assertEqual(len(urls), 1)
            self.assertTrue(urls[0].startswith(_BASE))

    def test_transport_error_does_not_leak_or_retry(self):
        calls = []

        def handle(request):
            calls.append(request)
            raise httpx.ReadTimeout("SECRET detail " + str(request.url))

        with self.assertRaises(StorageError) as error:
            self.read(self.client(handle))
        self.assertEqual(len(calls), 1)
        self.assertNotIn("SECRET", str(error.exception))
        self.assertNotIn(str(_KEY), str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_one_inflight_per_transport_and_release_on_failure(self):
        called = []

        def handle(request):
            called.append(request.method)
            with self.assertRaises(StorageError):
                self.read(client)
            if len(called) == 1:
                return response(500)
            return response(200, _BYTES)

        client = self.client(handle)
        with self.assertRaises(StorageError):
            self.read(client)
        self.assertEqual(self.read(client), _BYTES)
        self.assertEqual(called, ["GET", "GET"])
