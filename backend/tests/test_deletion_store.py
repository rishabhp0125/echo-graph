"""Owner erasure and durable outbox on disposable PostgreSQL only.

The tests use synthetic metadata, abstract SQL payloads, and in-memory fake
storage. No private recordings, external storage or provider changes.
"""
from array import array
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import json
import sys
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.audio_features import _extract_pcm
from echograph.deletion_store import DeletionStore, DeletionWorkerStore
from echograph.hosted_storage import HostedErasureStorage, HostedObjectTransport
from echograph.private_storage import StorageError
from echograph.job_store import JobStore, WorkerJobStore
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.pitch_analysis import analyze_pitch_pcm
from echograph.recording_contract import RecordingQuotaExceeded
from echograph.recording_store import RecordingStore
from echograph.result_store import ResultStore, WorkerResultStore
from echograph.retrieval_features import derive_descriptor
from echograph.retrieval_service import index_authorized_result
from echograph.retrieval_vector_store import RetrievalVectorStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


def _observations():
    # Constant nonmusical calibration samples only; no melody or recording.
    raw = array("h", [8192]) * 8000
    if sys.byteorder != "little":
        raw.byteswap()
    pcm = raw.tobytes()
    return _extract_pcm(pcm), analyze_pitch_pcm(pcm)


class _Storage:
    """Deterministic fake: never accesses a filesystem or hosted provider."""
    def __init__(self, *keys):
        self.objects = set(keys)
        self.calls = []
        self.fails = False

    def delete(self, key):
        self.calls.append(key)
        if self.fails:
            raise OSError("simulated erasure failure")
        self.objects.discard(key)


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class DeletionStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("disposable PostgreSQL echograph_test required")
        cls.admin = create_engine(url, hide_parameters=True)
        cls.addClassCleanup(cls.admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)
            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            cls.addClassCleanup(engine.dispose)
            return engine

        cls.api = role_engine("echograph_workspace_runtime")
        cls.analysis = role_engine("echograph_analysis_worker_runtime")
        cls.eraser = role_engine("echograph_deletion_worker_runtime")
        cls.deletion = DeletionStore(cls.api)
        cls.worker = DeletionWorkerStore(cls.eraser)
        cls.recordings = RecordingStore(cls.api)
        cls.jobs = JobStore(cls.api)
        cls.results = ResultStore(cls.api)
        cls.vectors = RetrievalVectorStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(owner, "Erasure integration")["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.pending_recording_deletions WHERE workspace_id=:w"),
                             {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"),
                             {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role, active=True):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role,active)
                VALUES (:w,:p,:r,:a)"""), {"w": workspace, "p": principal, "r": role, "a": active})
        return principal

    def add(self, owner, workspace, key=None, size=44):
        key = key or uuid4()
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        validated = AudioValidation(size, sha256(uuid4().bytes).hexdigest(), 1.0, 8000, 1,
                                    "pcm_s16le", "wav")
        row = self.recordings.create_recording(owner, workspace, metadata, validated, key)
        return row["id"], key

    def pending(self, workspace):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT object_key,size_bytes
                FROM echograph.pending_recording_deletions WHERE workspace_id=:w"""),
                {"w": workspace}).all()

    def test_owner_only_scoped_and_repeated_request(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        record, key = self.add(owner, workspace)
        other_record, other_key = self.add(other, other_workspace)
        for principal in (
            other, self.member(workspace, "viewer"), self.member(workspace, "editor"),
            self.member(workspace, "contributor"), self.member(workspace, "owner", False),
        ):
            self.assertFalse(self.deletion.request(principal, workspace, record))
        self.assertFalse(self.deletion.request(owner, workspace, other_record))
        self.assertFalse(self.deletion.request(owner, other_workspace, other_record))
        self.assertFalse(self.deletion.request(owner, workspace, uuid4()))
        with self.assertRaises(ValueError):
            self.deletion.request(str(owner), workspace, record)
        self.assertEqual(self.pending(workspace), [])
        self.assertTrue(self.deletion.request(owner, workspace, record))
        self.assertFalse(self.deletion.request(owner, workspace, record))
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertEqual(self.recordings.list_recordings(other, other_workspace)[0]["id"], other_record)
        self.assertEqual(self.pending(workspace), [(key, 44)])
        self.assertEqual(self.pending(other_workspace), [])
        storage = _Storage(key, other_key)
        self.assertTrue(self.worker.process_next(storage))
        self.assertFalse(self.worker.process_next(storage))
        self.assertEqual(storage.calls, [key])
        self.assertEqual(storage.objects, {other_key})
        self.assertEqual(self.pending(workspace), [])

    def test_completed_result_and_vector_erased_and_running_lease_fenced(self):
        owner, workspace = self.workspace()
        completed_id, completed_key = self.add(owner, workspace)
        job = self.jobs.enqueue(owner, workspace, completed_id)
        lease = WorkerJobStore(self.analysis).claim_next()
        self.assertEqual(lease.id, job["id"])
        acoustic, pitch = _observations()
        worker_results = WorkerResultStore(self.analysis)
        self.assertTrue(worker_results.complete(lease, acoustic, pitch))
        descriptor = derive_descriptor(acoustic, pitch)
        self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, completed_id))
        self.assertEqual(self.vectors.search(owner, workspace, descriptor)[0]["recording_id"], completed_id)
        self.assertTrue(self.deletion.request(owner, workspace, completed_id))
        self.assertIsNone(self.jobs.get_status(owner, workspace, completed_id))
        self.assertIsNone(self.results.get_result(owner, workspace, completed_id))
        self.assertEqual(self.vectors.search(owner, workspace, descriptor), [])
        with self.admin.connect() as conn:
            for table in ("analysis_jobs", "analysis_results", "retrieval_vectors"):
                column = "id" if table == "analysis_jobs" else "job_id"
                self.assertEqual(conn.execute(text(f"SELECT count(*) FROM echograph.{table} WHERE {column}=:j"),
                                              {"j": job["id"]}).scalar_one(), 0)

        running_id, running_key = self.add(owner, workspace)
        self.jobs.enqueue(owner, workspace, running_id)
        running = WorkerJobStore(self.analysis).claim_next()
        self.assertEqual(running.recording_id, running_id)
        self.assertTrue(self.deletion.request(owner, workspace, running_id))
        self.assertFalse(worker_results.complete(running, acoustic, pitch))
        self.assertEqual(set(self.pending(workspace)), {(running_key, 44), (completed_key, 44)})

    def test_outbox_failure_rollback_and_quota_reservation(self):
        owner, workspace = self.workspace()
        record, key = self.add(owner, workspace, size=4096)
        other, other_workspace = self.workspace()
        with self.api.begin() as conn:
            # Explicit rollback of the request restores live data and outbox.
            self.assertTrue(conn.execute(text("SELECT echograph.request_recording_deletion(:p,:w,:r)"),
                                        {"p": owner, "w": workspace, "r": record}).scalar_one())
            conn.rollback()
        self.assertEqual(self.pending(workspace), [])
        self.assertEqual(self.recordings.list_recordings(owner, workspace)[0]["id"], record)
        self.assertTrue(self.deletion.request(owner, workspace, record))
        with self.assertRaises(IntegrityError):
            self.add(other, other_workspace, key=key)
        with self.assertRaises(IntegrityError), self.admin.begin() as conn:
            conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        # The locked allocation view still counts pending bytes and object slot.
        with patch("echograph.recording_store.MAX_WORKSPACE_RECORDING_BYTES", 4096):
            with self.assertRaises(RecordingQuotaExceeded):
                self.add(owner, workspace, size=1)
        with patch("echograph.recording_store.MAX_WORKSPACE_RECORDINGS", 1):
            with self.assertRaises(RecordingQuotaExceeded):
                self.add(owner, workspace)
        storage = _Storage(key)
        storage.fails = True
        with self.assertRaises(OSError):
            self.worker.process_next(storage)
        self.assertEqual(self.pending(workspace), [(key, 4096)])
        self.assertEqual(storage.objects, {key})
        storage.fails = False
        self.assertTrue(self.worker.process_next(storage))
        self.assertEqual(storage.calls, [key, key])
        self.assertEqual(self.pending(workspace), [])
        with patch("echograph.recording_store.MAX_WORKSPACE_RECORDING_BYTES", 4096):
            self.add(owner, workspace, size=4096)

    def test_hosted_erasure_ambiguous_outcome_keeps_outbox_and_quota(self):
        owner, workspace = self.workspace()
        record, key = self.add(owner, workspace, size=4096)
        self.assertTrue(self.deletion.request(owner, workspace, record))
        calls = []
        outcomes = iter([
            httpx.Response(200, stream=httpx.ByteStream(b"[]")),
            httpx.Response(403, stream=httpx.ByteStream(b'{"message":"denied"}')),
            httpx.ReadTimeout("simulated ambiguous response"),
            httpx.Response(200, stream=httpx.ByteStream(json.dumps([{"name": key.hex}]).encode())),
        ])

        def handler(request):
            calls.append((request.method, request.url.path, request.content))
            outcome = next(outcomes)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        transport = HostedObjectTransport(
            project_ref="abcdefghijklmnopqrst", bucket="private-recordings",
            api_key="test-key", bearer_token="test-token",
            transport=httpx.MockTransport(handler),
        )
        self.addCleanup(transport.close)
        storage = HostedErasureStorage(transport)
        for _ in range(3):
            with self.assertRaises(StorageError):
                self.worker.process_next(storage)
            self.assertEqual(self.pending(workspace), [(key, 4096)])
            self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
            with patch("echograph.recording_store.MAX_WORKSPACE_RECORDING_BYTES", 4096):
                with self.assertRaises(RecordingQuotaExceeded):
                    self.add(owner, workspace, size=1)
        self.assertTrue(self.worker.process_next(storage))
        self.assertEqual(self.pending(workspace), [])
        self.assertFalse(self.worker.process_next(storage))
        self.assertEqual(len(calls), 4)
        for method, path, body in calls:
            self.assertEqual(method, "DELETE")
            self.assertEqual(path, "/storage/v1/object/private-recordings")
            self.assertEqual(json.loads(body), {"prefixes": [key.hex]})
        with patch("echograph.recording_store.MAX_WORKSPACE_RECORDING_BYTES", 4096):
            self.add(owner, workspace, size=4096)

    def test_concurrent_request_single_winner_and_worker_ack_fence(self):
        owner, workspace = self.workspace()
        record, key = self.add(owner, workspace)
        barrier = Barrier(2, timeout=10)

        def request(_):
            barrier.wait()
            return self.deletion.request(owner, workspace, record)
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(request, range(2), timeout=20)), [False, True])
        self.assertEqual(self.pending(workspace), [(key, 44)])
        # The trusted worker cannot acknowledge an unclaimed key in a new transaction.
        with self.eraser.begin() as conn:
            self.assertFalse(conn.execute(text("SELECT echograph.ack_recording_deletion(:k)"),
                                         {"k": key}).scalar_one())
        with self.eraser.begin() as conn:
            self.assertEqual(conn.execute(text("SELECT echograph.lock_next_recording_deletion()")).scalar_one(), key)
            with self.eraser.begin() as other:
                self.assertIsNone(other.execute(text("SELECT echograph.lock_next_recording_deletion()")).scalar_one())
            # Deliberately abandon the claim; next transaction must reclaim.
        with self.eraser.begin() as conn:
            self.assertFalse(conn.execute(text("SELECT echograph.ack_recording_deletion(:k)"),
                                         {"k": key}).scalar_one())
        self.assertTrue(self.worker.process_next(_Storage(key)))

    def test_scoped_grants(self):
        owner, workspace = self.workspace()
        record, key = self.add(owner, workspace)
        self.assertTrue(self.deletion.request(owner, workspace, record))
        denied = (
            (self.api, "SELECT * FROM echograph.pending_recording_deletions", {}),
            (self.api, "SELECT echograph.lock_next_recording_deletion()", {}),
            (self.api, "SELECT echograph.ack_recording_deletion(:k)", {"k": key}),
            (self.analysis, "SELECT echograph.lock_next_recording_deletion()", {}),
            (self.analysis, "SELECT echograph.request_recording_deletion(:p,:w,:r)",
             {"p": owner, "w": workspace, "r": record}),
            (self.eraser, "SELECT * FROM echograph.recordings", {}),
            (self.eraser, "SELECT * FROM echograph.pending_recording_deletions", {}),
            (self.eraser, "SELECT echograph.request_recording_deletion(:p,:w,:r)",
             {"p": owner, "w": workspace, "r": record}),
        )
        for engine, sql, params in denied:
            with self.subTest(sql=sql), self.assertRaises(DBAPIError) as error, engine.begin() as conn:
                conn.execute(text(sql), params)
            self.assertEqual(error.exception.orig.sqlstate, "42501")


if __name__ == "__main__":
    unittest.main()
