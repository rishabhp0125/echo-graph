"""Internal indexing uses authoritative results, not client-supplied vectors."""
from dataclasses import asdict
import unittest
from unittest.mock import Mock
from uuid import uuid4

from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import analyze_pitch_pcm
from echograph.retrieval_service import index_authorized_result


class RetrievalServiceTests(unittest.TestCase):
    def test_current_result_only(self):
        results, vectors = Mock(), Mock()
        principal, workspace, recording, job = (uuid4() for _ in range(4))
        # Nonmusical constant DC numerical calibration, not a musical recording.
        samples = (1600).to_bytes(2, "little", signed=True) * 8000
        import json
        payload = json.loads(json.dumps({"acoustic": asdict(_extract_pcm(samples)),
                                         "pitch": asdict(analyze_pitch_pcm(samples))}))
        results.get_result.return_value = {"schema_version": "analysis-result-v1", "job_id": job, "payload": payload}
        vectors.index_result.return_value = True
        self.assertTrue(index_authorized_result(results, vectors, principal, workspace, recording))
        args = vectors.index_result.call_args.args
        self.assertEqual(args[:4], (principal, workspace, recording, job))
        self.assertIsNotNone(args[4].acoustic_vector)
        self.assertIsNone(args[4].pitch_vector)
        vectors.index_result.return_value = False
        self.assertFalse(index_authorized_result(results, vectors, principal, workspace, recording))

    def test_unavailable_and_silent_not_indexed(self):
        results, vectors = Mock(), Mock()
        principal, workspace, recording, job = (uuid4() for _ in range(4))
        for row in (None, {"schema_version": "unknown"}):
            results.get_result.return_value = row
            self.assertFalse(index_authorized_result(results, vectors, principal, workspace, recording))
        import json
        samples = bytes(16000)
        payload = json.loads(json.dumps({"acoustic": asdict(_extract_pcm(samples)),
                                         "pitch": asdict(analyze_pitch_pcm(samples))}))
        results.get_result.return_value = {"schema_version": "analysis-result-v1", "job_id": job, "payload": payload}
        self.assertFalse(index_authorized_result(results, vectors, principal, workspace, recording))
        vectors.index_result.assert_not_called()
