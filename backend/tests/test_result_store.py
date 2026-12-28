"""Bounded derived evidence and disposable PostgreSQL leased read/write tests."""
from dataclasses import replace
from hashlib import sha256
import os
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.audio_features import _extract_pcm
from echograph.job_store import JobStore, WorkerJobStore
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.pitch_analysis import analyze_pitch_pcm
from echograph.recording_store import RecordingStore
from echograph.result_store import ResultStore, WorkerResultStore, serialize_result
from echograph.workspace_store import WorkspaceStore

_TEST_URL = os.environ.get("TEST_DATABASE_URL")


def evidence():
    # Nonmusical all-zero calibration; no fetched/created musical material.
    pcm = bytes(16000)
    return _extract_pcm(pcm), analyze_pitch_pcm(pcm)


class ResultContractTests(unittest.TestCase):
    def test_bounded_and_strict_versioned_shape(self):
        acoustic, pitch = evidence()
        encoded = serialize_result(acoustic, pitch)
        self.assertLess(len(encoded), 262144)
        self.assertNotIn("object_key", encoded)
        for invalid in (
            replace(acoustic, version="untrusted"),
            replace(acoustic, sample_count=0),
            replace(acoustic, windows=()),
            replace(acoustic, overall=replace(acoustic.overall, rms=float("nan"))),
            replace(acoustic, windows=(replace(acoustic.windows[0], end_sample=0),)),
        ):
            with self.assertRaises(ValueError):
                serialize_result(invalid, pitch)
        with self.assertRaises(ValueError):
            serialize_result(acoustic, replace(pitch, frames=()))
        with self.assertRaises(ValueError):
            serialize_result(acoustic, replace(pitch, tonic_reason="private arbitrary text"))

    def test_short_and_max_duration_calibration(self):
        for sample_count in (1, 16001, 300 * 8000):
            pcm = bytes(2 * sample_count)
            encoded = serialize_result(_extract_pcm(pcm), analyze_pitch_pcm(pcm))
            self.assertLessEqual(len(encoded.encode()), 262144)


@unittest.skipUnless(_TEST_URL, "TEST_DATABASE_URL unset; PostgreSQL tests not run")
class ResultPersistenceTests(unittest.TestCase):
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

        cls.api_engine = role_engine("echograph_workspace_runtime")
        cls.worker_engine = role_engine("echograph_analysis_worker_runtime")
        cls.jobs = JobStore(cls.api_engine)
        cls.results = ResultStore(cls.api_engine)
        cls.worker = WorkerJobStore(cls.worker_engine)
        cls.worker_results = WorkerResultStore(cls.worker_engine)

    def fixture(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(owner, "Result integration")["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)

        key = uuid4()
        validation = AudioValidation(44, sha256(uuid4().bytes).hexdigest(), 1.0, 8000, 1, "pcm_s16le", "wav")
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        recording = RecordingStore(self.admin).create_recording(owner, workspace, metadata, validation, key)["id"]
        return owner, workspace, recording, key, validation

    def member(self, workspace, role):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,:r)
            """), {"w": workspace, "p": principal, "r": role})
        return principal

    def test_fenced_read_atomic_success_and_scope(self):
        owner, workspace, recording, key, validation = self.fixture()
        viewer = self.member(workspace, "viewer")
        _, other, _, _, _ = self.fixture()
        queued = self.jobs.enqueue(owner, workspace, recording)
        lease = self.worker.claim_next()
        self.assertEqual(lease.id, queued["id"])
        actual = self.worker_results.get_input(lease)
        self.assertEqual((actual.object_key, actual.validation), (key, validation))
        self.assertIsNone(self.worker_results.get_input(replace(lease, token=uuid4())))
        self.assertIsNone(self.worker_results.get_input(replace(lease, workspace_id=other)))
        self.assertIsNone(self.results.get_result(owner, workspace, recording))
        acoustic, pitch = evidence()
        self.assertTrue(self.worker_results.complete(lease, acoustic, pitch))
        self.assertFalse(self.worker_results.complete(lease, acoustic, pitch))
        self.assertIsNone(self.worker_results.get_input(lease))
        self.assertEqual(self.jobs.get_status(owner, workspace, recording)["status"], "succeeded")
        row = self.results.get_result(viewer, workspace, recording)
        self.assertEqual(row["schema_version"], "analysis-result-v1")
        self.assertEqual(row["payload"]["acoustic"]["overall"]["rms"], 0)
        self.assertNotIn("object_key", str(row))
        self.assertEqual(self.results.get_result(owner, workspace, recording), row)
        for p, w in ((uuid4(), workspace), (owner, other)):
            self.assertIsNone(self.results.get_result(p, w, recording))
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:p"),
                         {"w": workspace, "p": viewer})
        self.assertIsNone(self.results.get_result(viewer, workspace, recording))

    def test_pair_snapshot_requires_both_current_scoped_results(self):
        owner, workspace, first, _, validation = self.fixture()
        second = RecordingStore(self.admin).create_recording(
            owner, workspace, UploadMetadata("second.wav", "audio/wav", "Second", True),
            replace(validation, sha256_hex=sha256(uuid4().bytes).hexdigest()), uuid4())["id"]
        outsider, other, foreign, _, _ = self.fixture()
        viewer = self.member(workspace, "viewer")
        for principal, wid, rid in ((owner, workspace, first), (owner, workspace, second),
                                    (outsider, other, foreign)):
            self.jobs.enqueue(principal, wid, rid)
            lease = self.worker.claim_next()
            self.assertEqual(lease.recording_id, rid)
            self.assertTrue(self.worker_results.complete(lease, *evidence()))
        pair = self.results.get_pair(viewer, workspace, first, second)
        self.assertEqual(pair, (self.results.get_result(viewer, workspace, first),
                                self.results.get_result(viewer, workspace, second)))
        self.assertIsNone(self.results.get_pair(viewer, workspace, first, foreign))
        self.assertIsNone(self.results.get_pair(outsider, workspace, first, second))
        with self.assertRaises(ValueError):
            self.results.get_pair(viewer, workspace, first, first)
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:p"),
                         {"w": workspace, "p": viewer})
        self.assertIsNone(self.results.get_pair(viewer, workspace, first, second))
        with self.admin.begin() as conn:
            conn.execute(text("DELETE FROM echograph.recordings WHERE id=:id"), {"id": second})
        self.assertIsNone(self.results.get_pair(owner, workspace, first, second))

    def test_requester_revocation_and_expired_lease_block_publication(self):
        owner, workspace, recording, _, _ = self.fixture()
        contributor = self.member(workspace, "contributor")
        self.jobs.enqueue(contributor, workspace, recording)
        lease = self.worker.claim_next()
        self.assertIsNotNone(self.worker_results.get_input(lease))
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:p"),
                         {"w": workspace, "p": contributor})
        acoustic, pitch = evidence()
        self.assertIsNone(self.worker_results.get_input(lease))
        self.assertFalse(self.worker_results.complete(lease, acoustic, pitch))
        self.assertIsNone(self.results.get_result(owner, workspace, recording))
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=true WHERE workspace_id=:w AND user_id=:p"),
                         {"w": workspace, "p": contributor})
            conn.execute(text("UPDATE echograph.analysis_jobs SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"),
                         {"id": lease.id})
        self.assertIsNone(self.worker_results.get_input(lease))
        self.assertFalse(self.worker_results.complete(lease, acoustic, pitch))
        next_lease = self.worker.claim_next()
        self.assertNotEqual(next_lease.token, lease.token)
        self.assertFalse(self.worker_results.complete(lease, acoustic, pitch))
        self.assertTrue(self.worker_results.complete(next_lease, acoustic, pitch))

    def test_invalid_payload_rolls_back_and_raw_grants_denied(self):
        owner, workspace, recording, _, _ = self.fixture()
        self.jobs.enqueue(owner, workspace, recording)
        lease = self.worker.claim_next()
        for engine, statement in (
            (self.worker_engine, "SELECT object_key FROM echograph.recordings"),
            (self.worker_engine, "SELECT requested_by FROM echograph.analysis_jobs"),
            (self.worker_engine, "SELECT payload FROM echograph.analysis_results"),
            (self.api_engine, "SELECT payload FROM echograph.analysis_results"),
            (self.api_engine, "SELECT * FROM echograph.worker_analysis_input(NULL,NULL,NULL,NULL,NULL)"),
        ):
            with self.assertRaises(DBAPIError) as err, engine.begin() as conn:
                conn.execute(text(statement))
            self.assertEqual(err.exception.orig.sqlstate, "42501")
        with self.assertRaises(IntegrityError), self.worker_engine.begin() as conn:
            conn.execute(text("""
                SELECT echograph.worker_complete_analysis(:id,:w,:r,:token,:attempt,
                    CAST(:payload AS jsonb))
            """), dict(id=lease.id, w=workspace, r=recording, token=lease.token, attempt=lease.attempt,
                       payload='{"acoustic":{"sample_count":8000},"pitch":{"sample_count":8000}}'))
        self.assertEqual(self.jobs.get_status(owner, workspace, recording)["status"], "running")
        self.assertIsNone(self.results.get_result(owner, workspace, recording))
        self.assertTrue(self.worker_results.complete(lease, *evidence()))


if __name__ == "__main__":
    unittest.main()
