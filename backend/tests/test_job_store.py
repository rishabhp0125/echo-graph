"""Disposable PostgreSQL integration, no audio bytes or production access."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import os
from threading import Barrier
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.job_contract import FailureCode, JobAccessDenied, MAX_ANALYSIS_ATTEMPTS
from echograph.job_store import JobStore, WorkerJobStore
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.recording_store import RecordingStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(_TEST_URL, "TEST_DATABASE_URL is unset; PostgreSQL tests not run")
class AnalysisJobTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("integration tests require disposable PostgreSQL echograph_test")
        cls.engine = create_engine(url, hide_parameters=True)
        cls.addClassCleanup(cls.engine.dispose)
        cls.api_engine = cls.role_engine(url, "echograph_workspace_runtime")
        cls.worker_engine = cls.role_engine(url, "echograph_analysis_worker_runtime")
        for engine in (cls.api_engine, cls.worker_engine):
            cls.addClassCleanup(engine.dispose)
        cls.job_store = JobStore(cls.api_engine)
        cls.worker = WorkerJobStore(cls.worker_engine)
        cls.workspaces = WorkspaceStore(cls.engine)
        cls.recordings = RecordingStore(cls.engine)

    @staticmethod
    def role_engine(url, role):
        engine = create_engine(url, hide_parameters=True)

        @event.listens_for(engine, "connect")
        def set_role(connection, _):
            # role is a hard-coded, test-only identifier.
            with connection.cursor() as cursor:
                cursor.execute(f"SET ROLE {role}")
            connection.commit()
        return engine

    def workspace(self):
        owner = uuid4()
        workspace = self.workspaces.create_workspace(owner, "Job integration test")["id"]

        def cleanup():
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})

        self.addCleanup(cleanup)
        return owner, workspace

    def recording(self, owner, workspace):
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        digest = sha256(uuid4().bytes).hexdigest()
        validation = AudioValidation(44, digest, 1.0, 8000, 1, "pcm_s16le", "wav")
        return self.recordings.create_recording(owner, workspace, metadata, validation, uuid4())["id"]

    def member(self, workspace, role):
        principal = uuid4()
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships (workspace_id,user_id,role)
                VALUES (:w,:p,:role)
            """), {"w": workspace, "p": principal, "role": role})
        return principal

    def set_available(self, job_id):
        with self.engine.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.analysis_jobs SET available_at=CURRENT_TIMESTAMP-interval '1 second' WHERE id=:id
            """), {"id": job_id})

    def expire(self, job_id):
        with self.engine.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.analysis_jobs SET lease_expires_at=CURRENT_TIMESTAMP-interval '1 second' WHERE id=:id
            """), {"id": job_id})

    def test_scoped_idempotent_enqueue_and_safe_status(self):
        owner, workspace = self.workspace()
        outsider, other_workspace = self.workspace()
        rec = self.recording(owner, workspace)
        viewer = self.member(workspace, "viewer")
        contributor = self.member(workspace, "contributor")
        self.assertIsNone(self.job_store.get_status(owner, workspace, rec))
        with self.assertRaises(JobAccessDenied):
            self.job_store.enqueue(viewer, workspace, rec)
        for principal, space, recording in (
            (outsider, workspace, rec),
            (outsider, other_workspace, rec),
            (owner, workspace, uuid4()),
        ):
            with self.assertRaises(JobAccessDenied):
                self.job_store.enqueue(principal, space, recording)
            self.assertIsNone(self.job_store.get_status(principal, space, recording))
        row = self.job_store.enqueue(owner, workspace, rec)
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempts"], 0)
        self.assertEqual(set(row), {"id","workspace_id","recording_id","status","attempts",
                                    "failure_code","created_at","updated_at"})
        self.assertEqual(self.job_store.enqueue(contributor, workspace, rec), row)
        self.assertEqual(self.job_store.get_status(viewer, workspace, rec), row)
        with self.assertRaises(JobAccessDenied):
            self.job_store.enqueue(viewer, workspace, rec)
        with self.engine.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:p"),
                         {"w": workspace, "p": contributor})
        self.assertIsNone(self.job_store.get_status(contributor, workspace, rec))
        with self.assertRaises(JobAccessDenied):
            self.job_store.enqueue(contributor, workspace, rec)

    def test_concurrent_enqueue_has_one_job(self):
        owner, workspace = self.workspace()
        rec = self.recording(owner, workspace)
        barrier = Barrier(2, timeout=10)

        def enqueue(_):
            barrier.wait()
            return self.job_store.enqueue(owner, workspace, rec)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = list(pool.map(enqueue, range(2), timeout=20))
        self.assertEqual(jobs[0]["id"], jobs[1]["id"])
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text("SELECT count(*) FROM echograph.analysis_jobs WHERE recording_id=:id"),
                                          {"id": rec}).scalar_one(), 1)

    def test_concurrent_claim_and_failure_retry_cap(self):
        owner, workspace = self.workspace()
        rec = self.recording(owner, workspace)
        job = self.job_store.enqueue(owner, workspace, rec)
        barrier = Barrier(2, timeout=10)

        def claim(_):
            barrier.wait()
            return self.worker.claim_next()
        with ThreadPoolExecutor(max_workers=2) as pool:
            leases = [lease for lease in pool.map(claim, range(2), timeout=20) if lease]
        self.assertEqual(len(leases), 1)
        lease = leases[0]
        self.assertEqual((lease.id, lease.attempt), (job["id"], 1))
        self.assertFalse(self.worker.fail(replace(lease, token=uuid4()), FailureCode.PROCESSING_FAILED, retryable=True))
        self.assertEqual(self.job_store.get_status(owner, workspace, rec)["status"], "running")
        for attempt in range(1, MAX_ANALYSIS_ATTEMPTS + 1):
            self.assertEqual(lease.attempt, attempt)
            self.assertTrue(self.worker.fail(lease, FailureCode.PROCESSING_FAILED, retryable=True))
            self.assertFalse(self.worker.fail(lease, FailureCode.DECODE_FAILED, retryable=False))
            row = self.job_store.get_status(owner, workspace, rec)
            self.assertEqual(row["failure_code"], "processing_failed")
            self.assertEqual(row["attempts"], attempt)
            if attempt < MAX_ANALYSIS_ATTEMPTS:
                self.assertEqual(row["status"], "queued")
                self.assertIsNone(self.worker.claim_next())
                self.set_available(job["id"])
                lease = self.worker.claim_next()
            else:
                self.assertEqual(row["status"], "failed")
                self.assertIsNone(self.worker.claim_next())
                self.assertEqual(self.job_store.enqueue(owner, workspace, rec), row)

    def test_expired_worker_is_fenced_and_last_expiry_terminal(self):
        owner, workspace = self.workspace()
        rec = self.recording(owner, workspace)
        job = self.job_store.enqueue(owner, workspace, rec)
        lease = self.worker.claim_next()
        for attempt in range(1, MAX_ANALYSIS_ATTEMPTS + 1):
            self.assertEqual(lease.attempt, attempt)
            self.expire(job["id"])
            self.assertFalse(self.worker.fail(lease, FailureCode.DECODE_FAILED, retryable=False))
            claimed = self.worker.claim_next()
            if attempt < MAX_ANALYSIS_ATTEMPTS:
                self.assertEqual(claimed.attempt, attempt + 1)
                self.assertNotEqual(claimed.token, lease.token)
                self.assertFalse(self.worker.fail(lease, FailureCode.DECODE_FAILED, retryable=False))
                lease = claimed
            else:
                self.assertIsNone(claimed)
                row = self.job_store.get_status(owner, workspace, rec)
                self.assertEqual((row["status"], row["failure_code"]), ("failed", "lease_expired"))

    def test_nonretryable_failure_and_invalid_error_input(self):
        owner, workspace = self.workspace()
        rec = self.recording(owner, workspace)
        self.job_store.enqueue(owner, workspace, rec)
        lease = self.worker.claim_next()
        with self.assertRaises(ValueError):
            self.worker.fail(lease, "arbitrary diagnostics", retryable=True)
        with self.assertRaises(ValueError):
            self.worker.fail(lease, FailureCode.LEASE_EXPIRED, retryable=True)
        self.assertTrue(self.worker.fail(lease, FailureCode.DECODE_FAILED, retryable=False))
        row = self.job_store.get_status(owner, workspace, rec)
        self.assertEqual((row["status"], row["attempts"], row["failure_code"]), ("failed", 1, "decode_failed"))
        self.assertIsNone(self.worker.claim_next())

    def test_database_scope_constraint_and_runtime_privileges(self):
        owner, workspace = self.workspace()
        _, other_workspace = self.workspace()
        rec = self.recording(owner, workspace)
        with self.assertRaises(IntegrityError), self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.analysis_jobs (id,workspace_id,recording_id)
                VALUES (:id,:w,:r)
            """), {"id": uuid4(), "w": other_workspace, "r": rec})
        self.job_store.enqueue(owner, workspace, rec)
        lease = self.worker.claim_next()
        self.assertNotIn(str(lease.token), repr(lease))
        with self.assertRaises(IntegrityError), self.worker_engine.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.analysis_jobs SET status='succeeded', lease_token=NULL,
                    lease_expires_at=NULL, failure_code=NULL WHERE id=:id
            """), {"id": lease.id})
        self.assertEqual(self.job_store.get_status(owner, workspace, rec)["status"], "running")
        forbidden = (
            (self.api_engine, "SELECT lease_token FROM echograph.analysis_jobs"),
            (self.api_engine, "UPDATE echograph.analysis_jobs SET attempts=3"),
            (self.api_engine, "DELETE FROM echograph.analysis_jobs"),
            (self.api_engine, "INSERT INTO echograph.analysis_jobs (status) VALUES ('succeeded')"),
            (self.worker_engine, "UPDATE echograph.analysis_jobs SET recording_id=recording_id"),
            (self.worker_engine, "DELETE FROM echograph.analysis_jobs"),
            (self.worker_engine, "SELECT object_key FROM echograph.recordings"),
            (self.worker_engine, "SELECT user_id FROM echograph.workspace_memberships"),
        )
        for db, statement in forbidden:
            with self.subTest(statement=statement), self.assertRaises(DBAPIError) as error, db.begin() as conn:
                conn.execute(text(statement))
            self.assertEqual(error.exception.orig.sqlstate, "42501")

    def test_real_runtime_http_scope_and_revocation(self):
        from fastapi.testclient import TestClient
        from echograph.api import create_app
        owner, workspace = self.workspace()
        viewer = self.member(workspace, "viewer")
        rec = self.recording(owner, workspace)
        path = f"/api/workspaces/{workspace}/recordings/{rec}/analysis"
        identities = {"owner": owner, "viewer": viewer}
        with TestClient(create_app(self.workspaces, identities.get,
                                   recording_store=self.recordings, recording_storage=object(),
                                   analysis_job_store=self.job_store)) as client:
            auth = {"Authorization": "Bearer owner"}
            read = {"Authorization": "Bearer viewer"}
            self.assertEqual(client.post(path, headers=read).status_code, 404)
            first = client.post(path, headers=auth)
            self.assertEqual(first.status_code, 202, first.text)
            self.assertEqual(first.json()["status"], "queued")
            self.assertEqual(client.get(path, headers=read).json(), first.json())
            with self.engine.begin() as conn:
                conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:p"),
                             {"w": workspace, "p": viewer})
            self.assertEqual(client.get(path, headers=read).status_code, 404)

    def test_invalid_scope_inputs(self):
        with self.assertRaises(ValueError):
            self.job_store.enqueue(str(uuid4()), uuid4(), uuid4())
        with self.assertRaises(ValueError):
            self.job_store.get_status(uuid4(), uuid4(), None)


if __name__ == "__main__":
    unittest.main()
