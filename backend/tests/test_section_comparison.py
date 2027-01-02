"""Section comparison contracts on abstract numbers; not musical accuracy."""
from dataclasses import asdict, replace
import json
import unittest
from unittest import mock

from section_fixtures import evidence, held, sequence, stretch

from echograph import section_comparison as engine
from echograph.audio_features import _extract_pcm
from echograph.retrieval_features import DescriptorError
from echograph.section_alignment import best_path, match_table
from echograph.section_comparison import (
    COMPARISON_VERSION, MAX_CELLS, MAX_SECTIONS, compare_pitch_sections,
    compare_result_sections,
)
from echograph.temporal_alignment import AlignmentError


A, B, C, X = (sequence(seed, 30) for seed in (1, 2, 3, 4))


def compare(source, candidate):
    return compare_pitch_sections(evidence(source), evidence(candidate))


def frames(span):
    """First and last observation index covered by a span."""
    return round(span.start_seconds * 2), int(span.end_seconds * 2)


def section(source, candidate):
    """A constructed section whose observations pair up in order."""
    pairs = tuple(zip(source, candidate))
    return engine._Found(4 * len(pairs), source, candidate, pairs, 0, 0, 0, 0, 0)


def payload(pitch, *, silent=False):
    raw = (0 if silent else 8192).to_bytes(2, "little", signed=True) * pitch.sample_count
    return json.loads(json.dumps(dict(acoustic=asdict(_extract_pcm(raw)), pitch=asdict(pitch))))


class SectionComparisonTests(unittest.TestCase):
    def assert_abstained(self, result, reason):
        self.assertEqual((result.status, result.reason), ("abstained", reason))
        self.assertEqual((result.sections, result.unmatched, result.changes), ((), (), ()))
        self.assertIsNone(result.source_matched_fraction)

    def test_identical_input(self):
        result = compare(A + B, A + B)
        self.assertEqual((result.status, result.version), ("compared", COMPARISON_VERSION))
        section, = result.sections
        self.assertEqual(frames(section.source_span), (0, 59))
        self.assertEqual(section.source_span, section.candidate_span)
        self.assertEqual((section.matched_observations, section.relation), (60, "matched"))
        self.assertEqual((section.offset_seconds, section.time_scale), (0, 1))
        self.assertEqual((section.agreement, section.mean_pitch_error_cents), (1, 0))
        self.assertEqual(section.evidence_level, "stronger")
        self.assertGreater(section.alignment_score, result.chance_reference_score)
        self.assertEqual((result.unmatched, result.changes), ((), ()))
        self.assertEqual(result.source_matched_fraction, 1)
        self.assertIn("unmatched_span_not_proven_structural_change", result.limitations)

    def test_offset_and_pitch_discrepancy(self):
        result = compare(A, X[:10] + [v * 1.01 for v in A])
        section, = result.sections
        self.assertEqual(section.offset_seconds, 5)
        self.assertAlmostEqual(section.mean_pitch_error_cents, 17.226351573, places=6)
        unmatched, = result.unmatched
        self.assertEqual((unmatched.side, frames(unmatched.span)), ("candidate", (0, 9)))
        self.assertEqual(unmatched.reason, "no_supported_correspondence")

    def test_supported_tempo_range(self):
        source = held(5, 20)
        for factor in (0.5, 0.75, 1.25, 1.5, 2.0):
            with self.subTest(factor=factor):
                result = compare(source, stretch(source, factor))
                section, = result.sections
                self.assertAlmostEqual(section.time_scale, factor, delta=0.02)
                self.assertEqual(result.source_matched_fraction, 1)

    def test_tempo_variation_without_held_values(self):
        section, = compare(A + B, stretch(A + B, 1.25)).sections
        self.assertAlmostEqual(section.time_scale, 1.25, delta=0.02)

    def test_insertion_deletion_substitution(self):
        for source, candidate, kind, side in (
            (A + B, A + X[:10] + B, "possible_insertion", "candidate_span"),
            (A + X[:10] + B, A + B, "possible_deletion", "source_span"),
        ):
            with self.subTest(kind=kind):
                result = compare(source, candidate)
                self.assertEqual(len(result.sections), 2)
                change, = result.changes
                self.assertEqual(change.kind, kind)
                first, last = frames(getattr(change, side))
                # Inserted indices are 30..39; chance matches can move an edge by two.
                self.assertTrue(28 <= first <= 32 and 37 <= last <= 41, (first, last))
        change, = compare(A + C + B, A + X + B).changes
        self.assertEqual(change.kind, "possible_substitution")
        self.assertIsNotNone(change.source_span)
        self.assertIsNotNone(change.candidate_span)

    def test_repeat_on_either_side(self):
        for source, candidate, relation in (
            (A + B, A + B + A, "repeated_in_candidate"),
            (A + B + A, A + B, "repeated_in_source"),
        ):
            with self.subTest(relation=relation):
                result = compare(source, candidate)
                self.assertEqual([s.relation for s in result.sections].count(relation), 1)
                self.assertEqual(result.unmatched, ())
                self.assertEqual(result.changes, ())

    def test_equal_repeats_are_marked_ambiguous(self):
        result = compare(A, A + X + A)
        self.assertEqual(len(result.sections), 2)
        self.assertTrue(all(s.ambiguous and s.evidence_level == "limited"
                            for s in result.sections))

    def test_reordered_sections(self):
        result = compare(A + B + C, A + C + B)
        self.assertEqual(len(result.sections), 3)
        self.assertEqual(sum(s.out_of_order for s in result.sections), 1)
        self.assertTrue(all(s.relation == "matched" for s in result.sections))
        self.assertEqual(result.changes, ())

    def test_evidence_score_equals_alignment_score_with_holds(self):
        for source, candidate in (
            ((0.0, 300.0, 700.0), (0.0, 300.0, 300.0, 700.0)),
            ((0.0, 300.0, 300.0, 700.0), (0.0, 300.0, 700.0)),
        ):
            table = match_table(source, candidate)
            score, steps = best_path(table, bytearray(len(source)), bytearray(len(candidate)))
            self.assertEqual(score, 14)
            self.assertEqual(engine._summarize(steps, table).score, score)

    def test_partial_overlap_is_never_part_of_one_chain(self):
        found = [section(range(0, 10), range(0, 10)), section(range(20, 30), range(9, 19))]
        chain = engine._order_chain(found)
        self.assertEqual(len(chain), 1)
        self.assertEqual(engine._competing(found), {0, 1})
        relations, moved = engine._relations(found, chain)
        self.assertEqual((relations, moved), (["matched", "matched"], set()))

    def test_partly_overlapping_sections_make_no_structural_claim(self):
        values = sequence(1, 60)
        for found in (
            # Shared candidate material, in order and inverted.
            [section(range(0, 10), range(0, 10)), section(range(20, 30), range(6, 16))],
            [section(range(0, 10), range(12, 22)), section(range(20, 30), range(6, 16))],
        ):
            with mock.patch.object(engine, "_search", return_value=(found, False)):
                result = compare(values, values)
            self.assertEqual(len(result.sections), 2)
            for item in result.sections:
                self.assertTrue(item.ambiguous)
                self.assertFalse(item.out_of_order)
                self.assertEqual(item.evidence_level, "limited")
            self.assertEqual(result.changes, ())

    def test_short_edge_overlap_is_trimmed_from_the_later_section(self):
        values = tuple(float(100 * i) for i in range(30))
        table = match_table(values, values)
        _, steps = best_path(table, bytearray(30), bytearray(30))
        accepted = [section(range(0, 12), range(0, 12))]
        trimmed = engine._summarize(
            engine._trim_edges(list(steps[10:]), table, accepted), table)
        self.assertEqual((trimmed.source, trimmed.candidate), (range(12, 30), range(12, 30)))
        # A longer partial overlap is left for the ambiguity rules.
        self.assertEqual(
            engine._trim_edges(list(steps[7:]), table, accepted), list(steps[7:]))

    def test_short_low_variety_input_is_not_complete_by_chance(self):
        self.assert_abstained(
            compare(sequence(0, 600, 3), sequence(100000, 30, 3)), "no_supported_section")

    def test_change_spans_never_cover_matched_material(self):
        a, b, m = sequence(1, 60), sequence(2, 60), sequence(3, 40)
        result = compare(a + sequence(4, 15) + m + sequence(5, 15) + b,
                         a + sequence(6, 15) + b + m)
        self.assertTrue(result.changes)
        for change in result.changes:
            for section in result.sections:
                for span, matched in ((change.source_span, section.source_span),
                                      (change.candidate_span, section.candidate_span)):
                    if span is not None:
                        first, last = frames(span)
                        low, high = frames(matched)
                        self.assertTrue(last < low or first > high, (change, section))

    def test_appended_noisier_repeat_is_not_reported_as_reordering(self):
        a, b = sequence(1, 60), sequence(2, 80)
        noisy = list(a)
        noisy[30] = None
        result = compare(a + b, noisy + sequence(8, 120) + b + sequence(9, 20) + a)
        self.assertFalse(any(s.out_of_order for s in result.sections))
        repeated, = [s for s in result.sections if s.relation != "matched"]
        self.assertGreater(repeated.candidate_span.start_seconds, 100)

    def test_mostly_missing_observations_abstain(self):
        values = [None if i % 2 else v for i, v in enumerate(sequence(1, 200))]
        self.assert_abstained(compare(values, values), "no_supported_section")

    def test_unrelated_input_abstains_with_no_difference_claims(self):
        result = compare(A, X)
        self.assert_abstained(result, "no_supported_section")
        self.assertIsNotNone(result.chance_reference_score)

    def test_stepwise_chance_resemblance_abstains(self):
        # Few levels, adjacent steps and held values: the false-match hazard.
        import random

        def walk(seed):
            rng, level, values = random.Random(seed), 3, []
            while len(values) < 600:
                level = min(6, max(0, level + rng.choice((-2, -1, 1, 2))))
                values += [120.0 * 2 ** (level / 12)] * rng.randint(1, 4)
            return values[:600]

        self.assert_abstained(compare(walk(1), walk(2)), "no_supported_section")

    def test_weak_evidence_abstains(self):
        for values, reason in (
            ([None] * 30, "insufficient_periodic_observations"),
            (A[:7], "insufficient_periodic_observations"),
            ([], "insufficient_periodic_observations"),
            ([150.0] * 30, "insufficient_pitch_variation"),
            # Three long held values: diverse but too few changes to identify.
            ([150.0] * 20 + [200.0] * 20 + [260.0] * 20, "no_supported_section"),
        ):
            with self.subTest(reason=reason, length=len(values)):
                self.assert_abstained(compare(values, values or A), reason)

    def test_missing_observations_are_not_matches(self):
        sparse = [None if i % 7 == 0 else v for i, v in enumerate(A + B)]
        section, = compare(A + B, sparse).sections
        self.assertEqual(section.matched_observations, sum(v is not None for v in sparse[1:]))
        self.assertGreater(section.unobserved_steps, 0)
        self.assertLess(section.source_coverage, 1)

    def test_unobserved_tail_is_not_reported_as_difference(self):
        result = compare(A + B + [None] * 20, A + B)
        unmatched, = result.unmatched
        self.assertEqual(unmatched.reason, "no_periodic_observations")
        self.assertEqual(result.changes, ())

    def test_many_repeats_are_bounded_and_flagged(self):
        motif = sequence(9, 20)
        result = compare(motif, motif * 30)
        self.assertEqual(len(result.sections), MAX_SECTIONS)
        self.assertTrue(result.search_truncated)
        # A truncated search cannot say what is unmatched.
        self.assertEqual((result.unmatched, result.changes), ((), ()))

    def test_cell_budget_is_respected(self):
        cells = []
        original = engine.best_path

        def counting(table, blocked_source, blocked_candidate):
            cells.append(blocked_source.count(0) * blocked_candidate.count(0))
            return original(table, blocked_source, blocked_candidate)

        values = sequence(11, 600)
        with mock.patch.object(engine, "best_path", counting):
            result = compare(values, values[300:] + values[:300])
        self.assertEqual(result.status, "compared")
        self.assertLessEqual(sum(cells), MAX_CELLS)

    def test_exhausted_budget_is_reported(self):
        with mock.patch.object(engine, "MAX_CELLS", 3 * 60 * 60):
            result = compare(A + B, A + B)
        self.assert_abstained(result, "no_supported_section")
        self.assertTrue(result.search_truncated)

    def test_deterministic(self):
        source, candidate = evidence(A + B + C), evidence(C + X + A + A)
        self.assertEqual(compare_pitch_sections(source, candidate),
                         compare_pitch_sections(source, candidate))

    def test_malformed_evidence_fails_closed(self):
        original = evidence(A)
        first = original.frames[0]
        for broken in (
            replace(original, sample_rate=16000),
            replace(original, frames=original.frames[:-1]),
            replace(original, frames=(replace(first, pitch_hz=float("nan")), *original.frames[1:])),
            replace(original, frames=(replace(first, pitch_hz=float("inf")), *original.frames[1:])),
            replace(original, frames=(replace(first, start_sample=1), *original.frames[1:])),
        ):
            for pair in ((broken, original), (original, broken)):
                with self.assertRaisesRegex(AlignmentError, "^Invalid pitch evidence$"):
                    compare_pitch_sections(*pair)
        with self.assertRaises(AlignmentError):
            compare(sequence(1, 601), A)

    def test_strict_payload_entry_point(self):
        original = payload(evidence(A))
        self.assertEqual(compare_result_sections(original, original).status, "compared")
        self.assert_abstained(
            compare_result_sections(payload(evidence(A), silent=True), original),
            "insufficient_acoustic_evidence")
        with self.assertRaises(DescriptorError):
            compare_result_sections({**original, "extra": True}, original)


if __name__ == "__main__":
    unittest.main()
