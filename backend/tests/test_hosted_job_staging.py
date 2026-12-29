"""Fenced hosted staging tests with fake transport; never contact a provider."""
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4

from echograph.hosted_adapter import HostedReadStaging
from echograph.hosted_job_staging import LeasedHostedReadStaging
from echograph.job_contract import JobLease
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.private_storage import PrivateStorage, StorageError


# Nonmusical opaque bytes; no decoder, actual recording or external request.
_BYTES = b"opaque-staging-fixture"
_META = dict(expected_size=len(_BYTES), expected_sha256=sha256(_BYTES).hexdigest())
_VALIDATION = AudioValidation(len(_BYTES), _META["expected_sha256"],
                              1.0, 8000, 1, "pcm_s16le", "wav")


class LeasedHostedReadStagingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.transport = Mock()
        self.transport.read_verified.return_value = _BYTES
        self.key = uuid4()
        self.lease = JobLease(uuid4(), uuid4(), uuid4(), uuid4(), 1,
                              datetime.now(timezone.utc))
        self.store = Mock()
        self.store.get_input.return_value = SimpleNamespace(
            object_key=self.key, validation=_VALIDATION)
        self.shared = HostedReadStaging(self.transport, PrivateStorage(self.root))
        self.bound = LeasedHostedReadStaging(self.shared, self.store, self.lease)

    def stage(self, **changes):
        return self.bound.stage_object(**dict(object_key=self.key, **_META) | changes)

    def test_current_exact_metadata_queried_twice(self):
        with self.stage() as (directory, filename):
            self.assertEqual((directory / filename).read_bytes(), _BYTES)
        self.transport.read_verified.assert_called_once_with(self.key, **_META)
        self.assertEqual(self.store.get_input.call_count, 2)
        self.assertTrue(all(args.args == (self.lease,)
                            for args in self.store.get_input.call_args_list))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrong_key_size_digest_never_downloaded(self):
        for changes in (dict(object_key=uuid4()), dict(expected_size=len(_BYTES)+1),
                        dict(expected_sha256="f"*64)):
            with self.subTest(changes=tuple(changes)):
                with self.assertRaises(StorageError), self.stage(**changes):
                    self.fail("unauthorized bytes yielded")
        self.transport.read_verified.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_revoked_or_store_error_never_yield_staged_bytes(self):
        source = self.store.get_input.return_value
        for outcome in (None, RuntimeError("restricted DB detail")):
            self.store.get_input.side_effect = [source, outcome]
            with self.assertRaises(StorageError) as error, self.stage():
                self.fail("revoked bytes yielded")
            self.assertNotIn("restricted DB detail", str(error.exception))
            self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_lease_rejected_before_transport(self):
        for lease in (None, replace(self.lease, token="bad"),
                      replace(self.lease, attempt=True),
                      replace(self.lease, attempt=0), replace(self.lease, attempt=4)):
            with self.assertRaisesRegex(ValueError, "Invalid analysis lease"):
                LeasedHostedReadStaging(self.shared, self.store, lease)
        self.store.get_input.assert_not_called()
        self.transport.read_verified.assert_not_called()


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class LeasedHostedReadStagingDBTests(unittest.TestCase):
    def test_real_worker_role_fence_revocation_and_deletion(self):
        # CI uses the existing disposable loopback PostgreSQL database. No
        # migrations, schema or provider access performed by this test.
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from echograph.deletion_store import DeletionStore
        from echograph.job_store import JobStore, WorkerJobStore
        from echograph.recording_store import RecordingStore
        from echograph.result_store import WorkerResultStore
        from echograph.workspace_store import WorkspaceStore

        url = make_url(os.environ["TEST_DATABASE_URL"])
        if (url.drivername != "postgresql+psycopg" or url.database != "echograph_test"
                or url.host not in {"localhost", "127.0.0.1", "::1"} or url.query):
            self.fail("Disposable local PostgreSQL echograph_test required")
        admin = create_engine(url, hide_parameters=True)
        self.addCleanup(admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)
            self.addCleanup(engine.dispose)

            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()

            return engine

        api = role_engine("echograph_workspace_runtime")
        worker = role_engine("echograph_analysis_worker_runtime")
        owner, requester, key = uuid4(), uuid4(), uuid4()
        workspace = WorkspaceStore(admin).create_workspace(owner, "Hosted staging test")["id"]

        def cleanup():
            with admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.pending_recording_deletions WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})

        self.addCleanup(cleanup)
        with admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,'contributor')
            """), {"w": workspace, "p": requester})
        recording = RecordingStore(admin).create_recording(
            owner, workspace, UploadMetadata("fixture.wav", "audio/wav", "Fixture", True),
            _VALIDATION, key)["id"]
        jobs = JobStore(api)
        worker_jobs = WorkerJobStore(worker)
        results = WorkerResultStore(worker)
        queued = jobs.enqueue(requester, workspace, recording)
        lease = worker_jobs.claim_next()
        self.assertEqual(lease.id, queued["id"])

        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        transport = Mock()
        transport.read_verified.return_value = _BYTES
        shared = HostedReadStaging(transport, PrivateStorage(root))

        def stage(leased=lease, store=results):
            return LeasedHostedReadStaging(shared, store, leased).stage_object(key, **_META)

        with stage() as (directory, filename):
            self.assertEqual((directory / filename).read_bytes(), _BYTES)
        self.assertEqual(list(root.iterdir()), [])
        self.assertEqual(transport.read_verified.call_count, 1)
        for invalid in (replace(lease, token=uuid4()), replace(lease, workspace_id=uuid4()),
                        replace(lease, recording_id=uuid4()), replace(lease, attempt=2)):
            with self.assertRaises(StorageError), stage(invalid):
                self.fail("stale or fabricated scope yielded")
        with self.assertRaises(StorageError), stage(store=WorkerResultStore(api)):
            self.fail("API role used worker-only input")
        self.assertEqual(transport.read_verified.call_count, 1)

        # Simulate revocation during fake download; the second DB read must
        # deny use and all private temporary bytes must be removed.
        def revoke(*_args, **_kwargs):
            with admin.begin() as conn:
                conn.execute(text("""
                    UPDATE echograph.workspace_memberships SET active=false
                    WHERE workspace_id=:w AND user_id=:p
                """), {"w": workspace, "p": requester})
            return _BYTES

        transport.read_verified.side_effect = revoke
        with self.assertRaises(StorageError), stage():
            self.fail("revoked requester yielded stage")
        self.assertEqual(list(root.iterdir()), [])
        self.assertEqual(transport.read_verified.call_count, 2)
        transport.read_verified.side_effect = None
        with self.assertRaises(StorageError), stage():
            self.fail("revoked requester downloaded again")
        self.assertEqual(transport.read_verified.call_count, 2)

        with admin.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.workspace_memberships SET active=true
                WHERE workspace_id=:w AND user_id=:p
            """), {"w": workspace, "p": requester})
            conn.execute(text("""
                UPDATE echograph.analysis_jobs SET lease_expires_at=clock_timestamp()-interval '1 second'
                WHERE id=:id
            """), {"id": lease.id})
        with self.assertRaises(StorageError), stage():
            self.fail("expired lease yielded stage")
        fresh = worker_jobs.claim_next()
        self.assertNotEqual(fresh.token, lease.token)
        with self.assertRaises(StorageError), stage():
            self.fail("replaced lease yielded stage")
        with stage(fresh) as (directory, filename):
            self.assertEqual((directory / filename).read_bytes(), _BYTES)
        self.assertEqual(transport.read_verified.call_count, 3)
        self.assertTrue(DeletionStore(api).request(owner, workspace, recording))
        with self.assertRaises(StorageError), stage(fresh):
            self.fail("pending erasure yielded stage")
        self.assertEqual(transport.read_verified.call_count, 3)
        self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
