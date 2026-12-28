"""Abstract numerical alignment contracts; no music or audio fixtures."""
from dataclasses import asdict, replace
import json
import unittest

from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, PITCH_VERSION, SAMPLE_RATE,
    PitchAnalysis, PitchFrame,
)
from echograph.retrieval_features import DescriptorError
from echograph.temporal_alignment import (
    AlignmentError, ALIGNMENT_VERSION, TimeSpan, align_authorized_results,
    align_pitch_evidence,
)


# Arbitrary numeric sensor-like values only, never rendered or played.
VALUES = (123.4, 271.8, 187.9, 319.1, 147.6, 222.8, 177.3, 299.7, 166.2, 256.3)


def evidence(values):
    frames = tuple(
        PitchFrame(i * HOP_SAMPLES, i * HOP_SAMPLES + FRAME_SAMPLES,
                   value, 0.95 if value is not None else None,
                   None if value is not None else "weak_periodicity")
        for i, value in enumerate(values)
    )
    count = (len(frames) - 1) * HOP_SAMPLES + FRAME_SAMPLES if frames else 1
    return PitchAnalysis(
        PITCH_VERSION, SAMPLE_RATE, count, FRAME_SAMPLES, HOP_SAMPLES, frames,
        None, "insufficient_class_diversity",
        None if frames else "recording_too_short",
    )


def payload(pitch, *, silent=False):
    # Nonmusical constant sensor-equivalent calibration only; no musical
    # material. Abstract pitch observations are independent contract data.
    raw = (0 if silent else 8192).to_bytes(2, "little", signed=True) * pitch.sample_count
    acoustic = _extract_pcm(raw)
    return json.loads(json.dumps(dict(acoustic=asdict(acoustic), pitch=asdict(pitch))))


class TemporalAlignmentTests(unittest.TestCase):
    def test_partial_correspondence_and_actual_observation_spans(self):
        left = evidence((450.0, 450.0, *VALUES, 500.0))
        right = evidence((700.0, *VALUES, 600.0, 600.0))
        result = align_pitch_evidence(left, right)
        self.assertEqual(result.status, "aligned")
        self.assertEqual(result.version, ALIGNMENT_VERSION)
        self.assertEqual(result.source_span,
                         TimeSpan(1.0, (11 * HOP_SAMPLES + FRAME_SAMPLES) / SAMPLE_RATE))
        self.assertEqual(result.candidate_span,
                         TimeSpan(0.5, (10 * HOP_SAMPLES + FRAME_SAMPLES) / SAMPLE_RATE))
        self.assertEqual(result.unmatched_source_before, TimeSpan(0.0, 1.0))
        self.assertEqual(result.unmatched_candidate_before, TimeSpan(0.0, 0.5))
        self.assertEqual(result.unmatched_source_after.end_seconds, left.sample_count / SAMPLE_RATE)
        self.assertEqual(result.unmatched_candidate_after.end_seconds, right.sample_count / SAMPLE_RATE)
        self.assertEqual(result.matched_observations, 10)
        self.assertEqual(result.source_coverage, 1.0)
        self.assertEqual(result.candidate_coverage, 1.0)
        self.assertEqual(result.pitch_error_cents, 0.0)
        self.assertIn("heuristic_evidence_not_calibrated_confidence", result.limitations)
        self.assertIn("outside_aligned_span_not_proven_structural_change", result.limitations)

    def test_local_warp_one_extra_observation(self):
        left = evidence(VALUES)
        right = evidence((*VALUES[:5], 580.0, *VALUES[5:]))
        result = align_pitch_evidence(left, right)
        self.assertEqual(result.status, "aligned")
        self.assertEqual(result.matched_observations, len(VALUES))
        self.assertEqual(result.source_coverage, 1.0)
        self.assertAlmostEqual(result.candidate_coverage, 10 / 11)

    def test_small_pitch_discrepancy_measured_not_calibrated(self):
        result = align_pitch_evidence(evidence(VALUES), evidence(tuple(x * 1.01 for x in VALUES)))
        self.assertEqual(result.status, "aligned")
        self.assertAlmostEqual(result.pitch_error_cents, 17.226351573, places=6)
        self.assertIsNone(result.reason)

    def test_unrelated_or_large_pitch_shift_abstains(self):
        result = align_pitch_evidence(evidence(VALUES), evidence(tuple(x + 400 for x in VALUES)))
        self.assertEqual(result.status, "abstained")
        self.assertEqual(result.reason, "insufficient_correspondence")
        self.assertIsNone(result.source_span)
        self.assertIsNone(result.pitch_error_cents)

    def test_sparse_or_stationary_data_abstains(self):
        for vals, reason in (
            ([None] * 20, "insufficient_periodic_observations"),
            (VALUES[:7], "insufficient_periodic_observations"),
            ([150.0] * 20, "insufficient_pitch_variation"),
            ([150.0, 250.0] * 10, "insufficient_pitch_variation"),
        ):
            with self.subTest(reason=reason):
                result = align_pitch_evidence(evidence(vals), evidence(VALUES))
                self.assertEqual(result.status, "abstained")
                self.assertEqual(result.reason, reason)
                self.assertEqual(result.matched_observations, 0)

    def test_missing_positions_not_counted_as_matches(self):
        left = evidence((*VALUES[:4], None, *VALUES[4:]))
        right = evidence((*VALUES[:4], None, *VALUES[4:]))
        result = align_pitch_evidence(left, right)
        self.assertEqual(result.status, "aligned")
        self.assertEqual(result.matched_observations, 10)
        self.assertAlmostEqual(result.source_coverage, 10 / 11)

    def test_repeated_disjoint_passage_abstains(self):
        result = align_pitch_evidence(
            evidence(VALUES), evidence((*VALUES, 600.0, 600.0, *VALUES)))
        self.assertEqual(result.reason, "ambiguous_repeated_correspondence")
        self.assertIsNone(result.candidate_span)

    def test_malformed_contract_fails_closed(self):
        original = evidence(VALUES)
        for broken in (
            replace(original, sample_rate=16000),
            replace(original, frames=original.frames[:-1]),
            replace(original, sample_count=SAMPLE_RATE * 301),
            replace(original, frames=(replace(original.frames[0], pitch_hz=float("nan")), *original.frames[1:])),
            replace(original, frames=(replace(original.frames[0], start_sample=1), *original.frames[1:])),
            replace(original, frames=(replace(original.frames[0], periodicity=True), *original.frames[1:])),
            replace(original, frames=(replace(original.frames[0], periodicity=0.1), *original.frames[1:])),
        ):
            with self.subTest(broken=broken):
                with self.assertRaisesRegex(AlignmentError, "^Invalid pitch evidence$"):
                    align_pitch_evidence(broken, original)

    def test_strict_v1_payload_and_silent_abstention(self):
        original = payload(evidence(VALUES))
        result = align_authorized_results(original, original)
        self.assertEqual(result.status, "aligned")
        silent = payload(evidence(VALUES), silent=True)
        self.assertEqual(align_authorized_results(silent, original).reason,
                         "insufficient_acoustic_evidence")
        corrupt = {**original, "extra": True}
        with self.assertRaises(DescriptorError):
            align_authorized_results(corrupt, original)

    def test_max_frame_inputs_and_deterministic_result(self):
        values = tuple(VALUES[i % len(VALUES)] for i in range(600))
        source = evidence(values)
        result = align_pitch_evidence(source, source)
        self.assertEqual(result.status, "aligned")
        self.assertEqual(result.matched_observations, 600)
        self.assertEqual(result, align_pitch_evidence(source, source))


if __name__ == "__main__":
    unittest.main()
