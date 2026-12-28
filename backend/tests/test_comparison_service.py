"""Abstract numeric alignment and authorization boundary tests; no musical audio."""
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from echograph.comparison_service import compare_recordings
from test_temporal_alignment import VALUES, evidence, payload


class ComparisonServiceTests(TestCase):
    def setUp(self):
        self.args = tuple(uuid4() for _ in range(4))
        self.pair = tuple(dict(job_id=uuid4(), schema_version="analysis-result-v1",
                               payload=payload(evidence(VALUES))) for _ in range(2))
        self.store = Mock()
        self.store.get_pair.return_value = self.pair

    def test_aligned_pair_uses_both_auth_checks(self):
        result = compare_recordings(self.store, *self.args)
        self.assertEqual(result.status, "aligned")
        self.assertEqual(result.matched_observations, len(VALUES))
        self.assertEqual(result.pitch_error_cents, 0)
        self.assertEqual(self.store.get_pair.call_count, 2)
        for call in self.store.get_pair.call_args_list:
            self.assertEqual(call.args, self.args)
        self.assertNotIn(str(self.pair[0]["job_id"]), repr(result))

    def test_missing_and_revoked_pair_never_return_evidence(self):
        for first, second in ((None, self.pair), (self.pair, None)):
            with self.subTest(first_exists=first is not None):
                self.store.get_pair.side_effect = [first, second]
                self.assertIsNone(compare_recordings(self.store, *self.args))

    def test_replacement_of_either_row_invalidates_result(self):
        for index in (0, 1):
            current = list(self.pair)
            current[index] = {**current[index], "job_id": uuid4()}
            self.store.get_pair.side_effect = [self.pair, tuple(current)]
            self.assertIsNone(compare_recordings(self.store, *self.args))

    def test_bad_scope_fails_before_store_read(self):
        for args in (("invalid", *self.args[1:]), (*self.args[:3], self.args[2])):
            with self.assertRaises(ValueError):
                compare_recordings(self.store, *args)
        self.store.get_pair.assert_not_called()

    def test_unknown_or_malformed_result_schema_abstains(self):
        for malformed in ([], self.pair[:1], (self.pair[0], self.pair[0]),
                          ({**self.pair[0], "schema_version": "future"}, self.pair[1])):
            self.store.get_pair.return_value = malformed
            self.assertIsNone(compare_recordings(self.store, *self.args))

    def test_insufficient_observations_are_not_match_claim(self):
        silent = {**self.pair[0], "payload": payload(evidence(VALUES), silent=True)}
        self.store.get_pair.return_value = (silent, self.pair[1])
        result = compare_recordings(self.store, *self.args)
        self.assertEqual(result.status, "abstained")
        self.assertIsNone(result.source_span)
        self.assertIsNone(result.pitch_error_cents)
