"""Numeric calibration and authorization tests; no musical or private audio."""
from dataclasses import asdict
import json
import os
import unittest
from unittest.mock import Mock
from uuid import UUID, uuid4

from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, PITCH_VERSION, PitchAnalysis, PitchFrame,
    analyze_pitch_pcm,
)
from echograph.recording_search import MAX_SEARCH_CANDIDATES, search_recording
from echograph.retrieval_features import DescriptorError


def result(amplitude, *, bins=None):
    # Nonmusical DC/silence calibration only; numerical histogram observations
    # are abstract contract data, not samples or a musical performance.
    count = 48000 if bins else 8000
    raw = amplitude.to_bytes(2, "little", signed=True) * count
    acoustic = _extract_pcm(raw)
    if bins:
        frames = tuple(
            PitchFrame(i * HOP_SAMPLES, i * HOP_SAMPLES + FRAME_SAMPLES,
                       hz, 0.95, None)
            for i, hz in enumerate(bins)
        )
        pitch = PitchAnalysis(PITCH_VERSION, 8000, count, FRAME_SAMPLES, HOP_SAMPLES,
                              frames, None, "insufficient_class_diversity", None)
    else:
        pitch = analyze_pitch_pcm(raw)
    return dict(job_id=uuid4(), schema_version="analysis-result-v1",
                payload=json.loads(json.dumps({"acoustic": asdict(acoustic),
                                               "pitch": asdict(pitch)})))


class RecordingSearchTests(unittest.TestCase):
    def setUp(self):
        self.results, self.vectors = Mock(), Mock()
        self.principal, self.workspace, self.source = (uuid4() for _ in range(3))
        self.rows = {self.source: result(8192)}
        self.vectors.search.return_value = []

        def read(p, w, r):
            self.assertEqual((p, w), (self.principal, self.workspace))
            return self.rows.get(r)
        self.results.get_result.side_effect = read

    def candidate(self, amplitude, *, numeric_id=None, bins=None):
        rec = UUID(int=numeric_id) if numeric_id is not None else uuid4()
        row = self.rows[rec] = result(amplitude, bins=bins)
        # Ignore raw candidate distances; recompute authoritative evidence.
        self.vectors.search.return_value.append(
            {"recording_id": rec, "job_id": row["job_id"], "distance": 0.999})
        return rec

    def search(self, **kwargs):
        return search_recording(self.results, self.vectors, self.principal,
                                self.workspace, self.source, **kwargs)

    def test_authorized_two_stage_rank_and_bounds(self):
        far = self.candidate(16384)
        same2 = self.candidate(8192, numeric_id=2)
        same1 = self.candidate(8192, numeric_id=1)
        output = self.search(limit=2)
        self.assertEqual(output.status, "ranked")
        self.assertEqual(output.source_span_seconds, (0.0, 1.0))
        self.assertEqual([m.recording_id for m in output.matches], [same1, same2])
        self.assertEqual([m.selected_distance for m in output.matches], [0.0, 0.0])
        self.assertEqual(output.matches[0].analysis_span_seconds, (0.0, 1.0))
        self.assertIsNone(output.matches[0].evidence.pitch_class_distance)
        self.assertIn("distances_not_calibrated_match_confidence", output.limitations)
        args, kwargs = self.vectors.search.call_args
        self.assertEqual(args[:2], (self.principal, self.workspace))
        self.assertEqual(kwargs, dict(component="acoustic", limit=10,
                                      exclude_recording_id=self.source))
        full = self.search()
        self.assertEqual(full.matches[-1].recording_id, far)
        self.assertAlmostEqual(full.matches[-1].selected_distance, 3 * 0.25 / 7)

    def test_source_missing_is_not_searchable(self):
        for row in (None, {"schema_version": "unknown", "job_id": uuid4()}):
            self.rows[self.source] = row
            output = self.search()
            self.assertEqual(output.status, "source_unavailable")
            self.assertIsNone(output.source_span_seconds)
            self.assertEqual(output.matches, ())
        self.vectors.search.assert_not_called()

    def test_silent_or_unsupported_query_abstains(self):
        self.assertEqual(self.search(component="pitch_class").status,
                         "insufficient_query_evidence")
        self.rows[self.source] = result(0)
        self.assertEqual(self.search().status, "insufficient_query_evidence")
        self.vectors.search.assert_not_called()

    def test_denied_stale_deleted_or_missing_evidence_candidates_omitted(self):
        denied = self.candidate(8192)
        changed = self.candidate(8192)
        silent = self.candidate(0)
        del self.rows[denied]
        self.rows[changed]["job_id"] = uuid4()
        output = self.search()
        self.assertEqual(output.status, "no_comparable_candidates")
        self.assertEqual(output.matches, ())
        self.assertNotIn(silent, [m.recording_id for m in output.matches])

    def test_source_revalidation_discards_all_candidates(self):
        self.candidate(8192)
        original = self.rows[self.source]
        read = self.results.get_result.side_effect
        for after in (None, {**original, "job_id": uuid4()}):
            current_candidate = read(self.principal, self.workspace,
                                     self.vectors.search.return_value[0]["recording_id"])
            self.results.get_result.side_effect = [original, current_candidate,
                                                   current_candidate, after]
            output = self.search()
            self.assertEqual(output.status, "source_unavailable")
            self.assertEqual(output.matches, ())
            self.assertIsNone(output.source_span_seconds)

    def test_candidate_revalidation_after_ranking(self):
        removed = self.candidate(8192, numeric_id=1)
        retained = self.candidate(16384, numeric_id=2)
        reads = {removed: 0}
        def read(p, w, rec):
            self.assertEqual((p, w), (self.principal, self.workspace))
            if rec == removed:
                reads[removed] += 1
                if reads[removed] > 1:
                    return None
            return self.rows.get(rec)
        self.results.get_result.side_effect = read
        output = self.search(limit=1)
        self.assertEqual([m.recording_id for m in output.matches], [retained])
        self.assertEqual(reads[removed], 2)

    def test_pitch_component_rotation_and_missing_pitch(self):
        self.rows[self.source] = result(8192, bins=[220.0] * 6 + [329.63] * 6)
        shifted = self.candidate(16384, numeric_id=1, bins=[246.94] * 6 + [369.99] * 6)
        same = self.candidate(8192, numeric_id=2, bins=[220.0] * 6 + [329.63] * 6)
        self.candidate(8192, numeric_id=3)
        output = self.search(component="pitch_class")
        self.assertEqual([m.recording_id for m in output.matches], [same, shifted])
        self.assertEqual([m.selected_distance for m in output.matches], [0.0, 1.0])
        rotated = self.search(component="pitch_class", transposition_invariant=True)
        self.assertEqual([m.recording_id for m in rotated.matches], [shifted, same])
        self.assertEqual(rotated.matches[0].evidence.candidate_rotation, 10)
        self.assertEqual(rotated.matches[0].selected_distance, 0.0)
        self.assertEqual(rotated.matches[0].analysis_span_seconds, (0.0, 6.0))

    def test_invalid_inputs_never_read(self):
        for kwargs in ({"limit": 0}, {"limit": True}, {"limit": 11},
                       {"component": "hybrid"}, {"transposition_invariant": True},
                       {"component": "pitch_class", "transposition_invariant": 1}):
            with self.assertRaises(ValueError):
                self.search(**kwargs)
        with self.assertRaises(ValueError):
            search_recording(self.results, self.vectors, "not-uuid", self.workspace, self.source)
        self.results.get_result.assert_not_called()

    def test_invalid_or_excess_candidate_pool_fails_closed(self):
        for rows in ([{}], [{"recording_id": self.source, "job_id": uuid4()}],
                     [{}] * (MAX_SEARCH_CANDIDATES + 1)):
            self.vectors.search.return_value = rows
            with self.assertRaises(DescriptorError):
                self.search()
        self.vectors.search.return_value = []
        self.candidate(8192)
        self.vectors.search.return_value *= 2
        with self.assertRaises(DescriptorError):
            self.search()


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class RecordingSearchIntegrationTests(unittest.TestCase):
    def test_real_scoped_recording_search_and_revocation(self):
        # Import only inside the CI integration test, so the pure unit tests
        # remain runnable in the restricted local workspace.
        from hashlib import sha256
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from echograph.job_store import JobStore, WorkerJobStore
        from echograph.media_validation import AudioValidation, UploadMetadata
        from echograph.recording_store import RecordingStore
        from echograph.result_store import ResultStore, WorkerResultStore
        from echograph.retrieval_service import index_authorized_result
        from echograph.retrieval_vector_store import RetrievalVectorStore
        from echograph.workspace_store import WorkspaceStore

        url = make_url(os.environ["TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("disposable PostgreSQL echograph_test required")
        admin = create_engine(url, hide_parameters=True)
        self.addCleanup(admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)
            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            self.addCleanup(engine.dispose)
            return engine

        api = role_engine("echograph_workspace_runtime")
        worker = role_engine("echograph_analysis_worker_runtime")
        results, vectors = ResultStore(api), RetrievalVectorStore(api)

        def workspace():
            owner = uuid4()
            wid = WorkspaceStore(admin).create_workspace(owner, "Recording search test")["id"]
            def cleanup():
                with admin.begin() as conn:
                    conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": wid})
                    conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": wid})
                    conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": wid})
            self.addCleanup(cleanup)
            return owner, wid

        def completed(owner, wid, amplitude):
            metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
            validation = AudioValidation(44, sha256(uuid4().bytes).hexdigest(),
                                         1.0, 8000, 1, "pcm_s16le", "wav")
            rec = RecordingStore(admin).create_recording(owner, wid, metadata, validation, uuid4())["id"]
            job = JobStore(api).enqueue(owner, wid, rec)
            lease = WorkerJobStore(worker).claim_next()
            self.assertEqual(lease.id, job["id"])
            pcm = amplitude.to_bytes(2, "little", signed=True) * 8000
            self.assertTrue(WorkerResultStore(worker).complete(
                lease, _extract_pcm(pcm), analyze_pitch_pcm(pcm)))
            self.assertTrue(index_authorized_result(results, vectors, owner, wid, rec))
            return rec

        owner, wid = workspace()
        stranger, other_wid = workspace()
        viewer = uuid4()
        with admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,'viewer')
            """), {"w": wid, "p": viewer})
        source = completed(owner, wid, 8192)
        far = completed(owner, wid, 16384)
        close = completed(owner, wid, 8192)
        external = completed(stranger, other_wid, 8192)
        outcome = search_recording(results, vectors, viewer, wid, source)
        self.assertEqual(outcome.status, "ranked")
        self.assertEqual([m.recording_id for m in outcome.matches], [close, far])
        self.assertEqual(outcome.matches[0].selected_distance, 0.0)
        self.assertNotIn(external, [m.recording_id for m in outcome.matches])
        denied = search_recording(results, vectors, stranger, wid, source)
        self.assertEqual(denied.status, "source_unavailable")
        self.assertEqual(denied.matches, ())
        with admin.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.workspace_memberships SET active=false
                WHERE workspace_id=:w AND user_id=:p
            """), {"w": wid, "p": viewer})
        self.assertEqual(search_recording(results, vectors, viewer, wid, source).status,
                         "source_unavailable")


if __name__ == "__main__":
    unittest.main()
