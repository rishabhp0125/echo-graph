"""Actual pgvector and scoped result indexing on disposable local PostgreSQL."""
from array import array
from dataclasses import replace
from hashlib import sha256
import os
import sys
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from echograph.audio_features import _extract_pcm
from echograph.job_store import JobStore, WorkerJobStore
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.pitch_analysis import analyze_pitch_pcm, PitchAnalysis, PitchFrame, PITCH_VERSION, FRAME_SAMPLES, HOP_SAMPLES
from echograph.recording_store import RecordingStore
from echograph.result_store import ResultStore, WorkerResultStore
from echograph.retrieval_features import DescriptorError, derive_descriptor
from echograph.retrieval_service import index_authorized_result
from echograph.retrieval_vector_store import RetrievalVectorStore
from echograph.workspace_store import WorkspaceStore

_TEST_URL = os.environ.get("TEST_DATABASE_URL")


def calibration(amplitude):
    # Nonmusical constant DC samples or silence only.
    values = array("h", [amplitude]) * 8000
    if sys.byteorder != "little":
        values.byteswap()
    pcm = values.tobytes()
    return _extract_pcm(pcm), analyze_pitch_pcm(pcm)


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class RetrievalVectorStoreTests(unittest.TestCase):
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
        cls.worker = role_engine("echograph_analysis_worker_runtime")
        cls.results = ResultStore(cls.api)
        cls.vectors = RetrievalVectorStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(owner, "Vector integration")["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,:r)
            """), {"w": workspace, "p": principal, "r": role})
        return principal

    def completed(self, owner, workspace, amplitude, observations=None):
        key = uuid4()
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        duration = 6.0 if observations is not None else 1.0
        validation = AudioValidation(44, sha256(uuid4().bytes).hexdigest(), duration, 8000, 1, "pcm_s16le", "wav")
        row = RecordingStore(self.admin).create_recording(owner, workspace, metadata, validation, key)
        rec = row["id"]
        job = JobStore(self.api).enqueue(owner, workspace, rec)
        lease = WorkerJobStore(self.worker).claim_next()
        self.assertEqual(lease.id, job["id"])
        acoustic, pitch = calibration(amplitude)
        if observations is not None:
            # Abstract class-bin measurements for numeric DB contract only.
            # Not audio, not a melody performance or musical accuracy claim.
            raw = array("h", [amplitude]) * 48000
            if sys.byteorder != "little":
                raw.byteswap()
            acoustic = _extract_pcm(raw.tobytes())
            frames = tuple(
                PitchFrame(i*HOP_SAMPLES, i*HOP_SAMPLES+FRAME_SAMPLES, hz, 0.95, None)
                for i, hz in enumerate(observations)
            )
            pitch = PitchAnalysis(PITCH_VERSION, 8000, 48000, FRAME_SAMPLES, HOP_SAMPLES,
                                  frames, None, "insufficient_class_diversity", None)
        self.assertTrue(WorkerResultStore(self.worker).complete(lease, acoustic, pitch))
        return rec, job["id"], derive_descriptor(acoustic, pitch)

    def test_authorized_index_and_exact_numeric_candidates(self):
        owner, workspace = self.workspace()
        other_owner, other_workspace = self.workspace()
        viewer = self.member(workspace, "viewer")
        rec1, job1, query = self.completed(owner, workspace, 8192)
        rec2, job2, other = self.completed(owner, workspace, 16384)
        rec3, _, _ = self.completed(other_owner, other_workspace, 8192)
        self.assertFalse(index_authorized_result(self.results, self.vectors, viewer, workspace, rec1))
        self.assertFalse(index_authorized_result(self.results, self.vectors, other_owner, workspace, rec1))
        self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, rec1))
        self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, rec1))
        self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, rec2))
        self.assertTrue(index_authorized_result(self.results, self.vectors, other_owner, other_workspace, rec3))
        self.assertFalse(self.vectors.index_result(owner, workspace, rec1, job2, query))
        self.assertFalse(self.vectors.index_result(owner, workspace, rec1, job1, other))
        rows = self.vectors.search(viewer, workspace, query)
        self.assertEqual([r["recording_id"] for r in rows], [rec1, rec2])
        self.assertEqual([r["job_id"] for r in rows], [job1, job2])
        self.assertEqual(rows[0]["distance"], 0.0)
        self.assertAlmostEqual(rows[1]["distance"], 3 * 0.25 / 7, places=6)
        self.assertEqual(self.vectors.search(viewer, workspace, query, limit=1), rows[:1])
        self.assertEqual(self.vectors.search(viewer, workspace, query, exclude_recording_id=rec1), rows[1:])
        self.assertEqual(self.vectors.search(other_owner, workspace, query), [])
        self.assertEqual(self.vectors.search(owner, other_workspace, query), [])
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:u"),
                         {"w": workspace, "u": viewer})
        self.assertEqual(self.vectors.search(viewer, workspace, query), [])

    def test_pitch_class_exact_distance_optional_component(self):
        owner, workspace = self.workspace()
        rec1, _, query = self.completed(owner, workspace, 8192, [220.0]*6 + [329.63]*6)
        rec2, _, _ = self.completed(owner, workspace, 8192, [246.94]*6 + [369.99]*6)
        rec3, _, _ = self.completed(owner, workspace, 8192)
        for rec in (rec1, rec2, rec3):
            self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, rec))
        rows = self.vectors.search(owner, workspace, query, component="pitch_class")
        self.assertEqual([r["recording_id"] for r in rows], [rec1, rec2])
        self.assertAlmostEqual(rows[0]["distance"], 0, places=6)
        self.assertAlmostEqual(rows[1]["distance"], 1, places=6)

    def test_missing_evidence_and_raw_grants(self):
        owner, workspace = self.workspace()
        rec, job, descriptor = self.completed(owner, workspace, 0)
        self.assertFalse(index_authorized_result(self.results, self.vectors, owner, workspace, rec))
        with self.assertRaises(DescriptorError):
            self.vectors.index_result(owner, workspace, rec, job, descriptor)
        with self.assertRaises(DescriptorError):
            self.vectors.search(owner, workspace, descriptor)
        rec2, _, query = self.completed(owner, workspace, 8192)
        self.assertTrue(index_authorized_result(self.results, self.vectors, owner, workspace, rec2))
        with self.assertRaises(DescriptorError):
            self.vectors.search(owner, workspace, query, component="pitch_class")
        with self.assertRaises(ValueError):
            self.vectors.search(owner, workspace, query, limit=11)
        with self.assertRaises(DescriptorError):
            self.vectors.search(owner, workspace, replace(query, acoustic_vector=(0.0,)))
        for role in (self.api, self.worker):
            with self.assertRaises(DBAPIError) as err, role.begin() as conn:
                conn.execute(text("SELECT * FROM echograph.retrieval_vectors"))
            self.assertEqual(err.exception.orig.sqlstate, "42501")
        with self.assertRaises(DBAPIError) as err, self.api.begin() as conn:
            conn.execute(text("""
                SELECT * FROM echograph.search_retrieval_vectors(:p,:w,'acoustic',
                    ARRAY[1.0]::real[],10,NULL)
            """), {"p": owner, "w": workspace})
        self.assertEqual(err.exception.orig.sqlstate, "22023")
        with self.admin.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT count(*) FROM echograph.retrieval_vectors v
                JOIN echograph.analysis_jobs j ON j.id=v.job_id WHERE j.workspace_id=:w
            """), {"w": workspace}).scalar_one(), 1)


if __name__ == "__main__":
    unittest.main()
