"""Scope and re-ranking tests with abstract alignment evidence, no musical audio."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from echograph.passage_search import search_passages
from echograph.retrieval_features import DescriptorError
from echograph.temporal_alignment import ALIGNMENT_VERSION, AlignmentResult, TimeSpan


def aligned(count, coverage=0.9, error=12):
    return AlignmentResult(ALIGNMENT_VERSION, "aligned", None,
                           TimeSpan(0, 4), TimeSpan(2, 6), count,
                           coverage, coverage, error)


class PassageSearchTests(unittest.TestCase):
    def setUp(self):
        self.scope = tuple(uuid4() for _ in range(3))
        self.results, self.vectors = Mock(), Mock()
        self.source = dict(job_id=uuid4(), schema_version="analysis-result-v1", payload={})
        self.results.get_result.return_value = self.source
        self.rows = {}
        self.vectors.search.return_value = []
        self.results.get_pair.side_effect = lambda p, w, s, c: (
            (self.source, self.rows[c]) if c in self.rows else None)
        self.hydrate = patch("echograph.passage_search.descriptor_from_result")
        self.descriptor = self.hydrate.start()
        self.addCleanup(self.hydrate.stop)
        self.descriptor.return_value = SimpleNamespace(acoustic_vector=(1,), pitch_vector=(1,))
        self.pitch_check = patch("echograph.passage_search.has_sufficient_pitch_observations")
        self.valid_pitch = self.pitch_check.start()
        self.addCleanup(self.pitch_check.stop)
        self.valid_pitch.return_value = True
        self.pitch_parse = patch("echograph.passage_search._pitch")
        self.pitch_parse.start()
        self.addCleanup(self.pitch_parse.stop)
        self.source["payload"]["pitch"] = {}
        self.align = patch("echograph.passage_search.align_authorized_results")
        self.evidence = self.align.start()
        self.addCleanup(self.align.stop)
        self.evidence.side_effect = lambda s, c: c["evidence"]

    def candidate(self, number, evidence):
        rid = UUID(int=number)
        row = dict(job_id=uuid4(), schema_version="analysis-result-v1", payload={"evidence": evidence})
        self.rows[rid] = row
        self.vectors.search.return_value.append(dict(recording_id=rid, job_id=row["job_id"]))
        return rid

    def search(self, **kw):
        return search_passages(self.results, self.vectors, *self.scope, **kw)

    def test_rank_coverage_error_and_stable_ties(self):
        self.candidate(9, aligned(8))
        self.candidate(7, aligned(12, .8, 2))
        self.candidate(4, aligned(12, .9, 3))
        self.candidate(3, aligned(12, .9, 3))
        self.candidate(2, aligned(12, .9, 2))
        self.candidate(1, AlignmentResult(ALIGNMENT_VERSION, "abstained", "ambiguous"))
        result = self.search(limit=3)
        self.assertEqual(result.status, "ranked")
        self.assertEqual([x.recording_id.int for x in result.matches], [2, 3, 4])
        self.assertEqual(result.matches[0].alignment.candidate_span, TimeSpan(2, 6))
        self.vectors.search.assert_called_once_with(*self.scope[:2], self.descriptor.return_value,
            component="acoustic", limit=10, exclude_recording_id=self.scope[2])
        for call in self.results.get_pair.call_args_list:
            self.assertEqual(call.args[:3], self.scope)

    def test_stale_revoked_and_abstaining_candidates_are_not_disclosed(self):
        stale = self.candidate(1, aligned(20))
        self.rows[stale]["job_id"] = uuid4()
        revoked = self.candidate(2, aligned(16))
        self.candidate(3, AlignmentResult(ALIGNMENT_VERSION, "abstained", "ambiguous"))
        read = self.results.get_pair.side_effect
        calls = 0
        def after(p,w,s,c):
            nonlocal calls
            if c == revoked:
                calls += 1
                if calls == 2:
                    return None
            return read(p,w,s,c)
        self.results.get_pair.side_effect = after
        self.assertEqual(self.search().status, "no_comparable_passages")
        self.assertEqual(self.evidence.call_count, 2)

    def test_source_revocation_suppresses_all_passages(self):
        self.candidate(1, aligned(20))
        self.results.get_result.side_effect = [self.source, None]
        result = self.search()
        self.assertEqual(result.status, "source_unavailable")
        self.assertEqual(result.matches, ())

    def test_missing_pitch_short_circuits(self):
        self.descriptor.return_value.pitch_vector = None
        self.valid_pitch.return_value = False
        self.assertEqual(self.search().status, "insufficient_query_evidence")
        self.vectors.search.assert_not_called()

    def test_invalid_request_and_pool_fail_closed(self):
        for limit in (0, 11, True):
            with self.assertRaises(ValueError):
                self.search(limit=limit)
        self.results.get_result.assert_not_called()
        self.vectors.search.return_value = [{}] * 11
        with self.assertRaises(DescriptorError):
            self.search()
        self.vectors.search.return_value = []
        self.candidate(1, aligned(12))
        self.vectors.search.return_value *= 2
        with self.assertRaises(DescriptorError):
            self.search()


if __name__ == "__main__":
    unittest.main()
