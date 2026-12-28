"""Isolated staging and mock-transport tests. No hosted provider connection."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID

import httpx

from echograph.hosted_adapter import HostedReadStaging
from echograph.hosted_storage import HostedObjectTransport
from echograph.media_validation import MAX_FILE_BYTES
from echograph.private_storage import PrivateStorage, StorageError

_KEY = UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
_BYTES = b"nonmusical-test-fixture"
_METADATA = {
    "expected_size": len(_BYTES),
    "expected_sha256": sha256(_BYTES).hexdigest(),
}


class _Stream(httpx.SyncByteStream):
    def __iter__(self):
        yield _BYTES[:3]
        yield _BYTES[3:]


class MockRead:
    def __init__(self, content=_BYTES):
        self.calls = []
        self.content = content

    def read_verified(self, key, **metadata):
        self.calls.append((key, metadata))
        if isinstance(self.content, Exception):
            raise self.content
        return self.content


class HostedReadStagingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.staging = PrivateStorage(self.root)
        self.transport = MockRead()
        self.adapter = HostedReadStaging(self.transport, self.staging)
        self.decisions = []

    def allow(self, key, size, digest):
        self.decisions.append((key, size, digest))
        return True

    def stage(self, **changes):
        return self.adapter.stage_object(**{
            "object_key": _KEY, **_METADATA, "authorize": self.allow, **changes,
        })

    def assert_empty(self):
        self.assertEqual(list(self.root.iterdir()), [])

    def test_verified_copy_private_and_ephemeral(self):
        with self.stage() as (directory, name):
            path = directory / name
            self.assertEqual(directory.parent, self.root)
            self.assertNotIn(_KEY.hex, str(path))
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o400)
            self.assertEqual(path.read_bytes(), _BYTES)
            self.assertEqual(self.transport.calls, [(_KEY, _METADATA)])
            self.assertEqual(self.decisions,
                             [(_KEY, len(_BYTES), _METADATA["expected_sha256"])] * 2)
        self.assert_empty()

    def test_mock_http_download_and_stage(self):
        requests = []

        def handler(request):
            requests.append((request.method, request.url.path))
            return httpx.Response(200, stream=_Stream(),
                                  headers={"Content-Length": str(len(_BYTES))})

        transport = HostedObjectTransport(
            project_ref="a" * 20, bucket="private-recordings",
            api_key="mock-api-key", bearer_token="mock-bearer",
            transport=httpx.MockTransport(handler))
        self.addCleanup(transport.close)
        self.adapter = HostedReadStaging(transport, self.staging)
        with self.stage() as (directory, name):
            self.assertEqual((directory / name).read_bytes(), _BYTES)
        self.assertEqual(requests, [
            ("GET", "/storage/v1/object/authenticated/private-recordings/" + _KEY.hex)])
        self.assert_empty()

    def test_unauthorized_or_unknown_not_fetched(self):
        for denied in (False, None, 1, "yes"):
            with self.subTest(denied=denied):
                with self.assertRaises(StorageError), self.stage(
                        authorize=lambda *_: denied):
                    self.fail("unauthorized stage yielded")
                self.assert_empty()
        self.assertEqual(self.transport.calls, [])

    def test_revocation_during_download_never_yields(self):
        decisions = iter((True, False))
        with self.assertRaises(StorageError), self.stage(
                authorize=lambda *_: next(decisions)):
            self.fail("revoked stage yielded")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_empty()

    def test_authorizer_error_not_disclosed(self):
        def fail(*_):
            raise RuntimeError("private SQL error: secret")
        with self.assertRaises(StorageError) as error, self.stage(authorize=fail):
            self.fail("failed authorization yielded")
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(self.transport.calls, [])
        self.assert_empty()

    def test_invalid_metadata_before_any_read_or_authorization(self):
        for changes in (
            {"object_key": "../object"}, {"expected_size": True},
            {"expected_size": 0}, {"expected_size": MAX_FILE_BYTES + 1},
            {"expected_sha256": "invalid"}, {"authorize": None},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(StorageError), self.stage(**changes):
                    self.fail("invalid metadata yielded")
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.decisions, [])
        self.assert_empty()

    def test_mismatch_and_transport_error_cleanup(self):
        for content in (_BYTES[:-1], _BYTES + b"x", b"x" * len(_BYTES),
                        bytearray(_BYTES), RuntimeError("private URL")):
            with self.subTest(content=type(content)):
                self.transport.content = content
                with self.assertRaises(StorageError) as error, self.stage():
                    self.fail("unverified content yielded")
                self.assertNotIn("private URL", str(error.exception))
                self.assert_empty()
        # A failed staged operation does not retain the lock.
        self.transport.content = _BYTES
        with self.stage():
            pass
        self.assert_empty()

    def test_busy_and_consumer_failure_cleanup(self):
        with self.assertRaisesRegex(RuntimeError, "consumer stopped"), self.stage():
            with self.assertRaisesRegex(StorageError, "busy"), self.stage():
                self.fail("concurrent stage yielded")
            raise RuntimeError("consumer stopped")
        self.assertEqual(len(self.transport.calls), 1)
        self.assert_empty()
        with self.stage():
            pass
        self.assert_empty()

    def test_exhausted_local_capacity_prevents_network_read(self):
        # Simulate four abandoned stage directories. Never remove them.
        for index in range(4):
            (self.root / ("stage-" + format(index, "032x"))).mkdir(mode=0o700)
        with self.assertRaises(StorageError), self.stage():
            self.fail("stage capacity exceeded")
        self.assertEqual(len(list(self.root.iterdir())), 4)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.decisions, [])


if __name__ == "__main__":
    unittest.main()
