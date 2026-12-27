"""Calibration and abstract feature tests, no musical audio or accuracy claims."""
from array import array
from dataclasses import replace
import math
import sys
import unittest

from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, PITCH_VERSION, SAMPLE_RATE, PitchAnalysis,
    PitchFrame, analyze_pitch_pcm,
)
from echograph.retrieval_features import (
    ACOUSTIC_DIMENSIONS, DESCRIPTOR_VERSION, PITCH_DIMENSIONS, DescriptorError,
    compare_descriptors, derive_descriptor,
)


def pcm(blocks):
    # Constant DC and silence blocks only: nonmusical calibration samples.
    samples = array("h")
    for value, length in blocks:
        samples.extend(array("h", [value]) * length)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def observations(histogram, sample_count):
    """Abstract frequency-bin measurements, not audio or a melody sequence."""
    count = max(0, (sample_count - FRAME_SAMPLES) // HOP_SAMPLES + 1)
    classes = [note for note, occurrences in histogram.items()
               for _ in range(occurrences)]
    frames = []
    for i in range(count):
        start = i * HOP_SAMPLES
        if i < len(classes):
            frames.append(PitchFrame(start, start + FRAME_SAMPLES,
                                     440 * 2 ** ((classes[i] - 69) / 12), 0.95, None))
        else:
            frames.append(PitchFrame(start, start + FRAME_SAMPLES,
                                     None, None, "low_ac_energy"))
    return PitchAnalysis(PITCH_VERSION, SAMPLE_RATE, sample_count,
                         FRAME_SAMPLES, HOP_SAMPLES, tuple(frames),
                         None, "calibration_only", None)


class RetrievalDescriptorTests(unittest.TestCase):
    def test_measured_acoustic_vector_and_determinism(self):
        raw = pcm([(0, SAMPLE_RATE), (16384, SAMPLE_RATE), (0, SAMPLE_RATE // 2)])
        acoustic = _extract_pcm(raw)
        pitch = analyze_pitch_pcm(raw)
        desc = derive_descriptor(acoustic, pitch)
        self.assertEqual(desc.version, DESCRIPTOR_VERSION)
        self.assertEqual(len(desc.acoustic_vector), len(ACOUSTIC_DIMENSIONS))
        mean_rms = (math.sqrt(0.125) + math.sqrt(1 / 6)) / 2
        rms_std = (math.sqrt(1 / 6) - math.sqrt(0.125)) / 2
        expected = (0.5 * math.sqrt(0.4), 0.5, 0.6, mean_rms, rms_std,
                    (0.5 + 1 / 3) / 2, (0.5 - 1 / 3) / 2)
        for actual, value in zip(desc.acoustic_vector, expected):
            self.assertAlmostEqual(actual, value, places=12)
        self.assertIsNone(desc.pitch_vector)
        self.assertEqual(desc.pitch_reason, "insufficient_pitch_class_evidence")
        self.assertEqual(desc, derive_descriptor(acoustic, pitch))
        comparison = compare_descriptors(desc, desc)
        self.assertEqual(comparison.acoustic_distance, 0)
        self.assertIsNone(comparison.pitch_class_distance)
        self.assertIsNone(comparison.candidate_rotation)

    def test_real_silent_samples_abstain_no_false_match(self):
        raw = pcm([(0, SAMPLE_RATE)])
        silent = derive_descriptor(_extract_pcm(raw), analyze_pitch_pcm(raw))
        self.assertIsNone(silent.acoustic_vector)
        self.assertIsNone(silent.pitch_vector)
        self.assertEqual(silent.acoustic_reason, "mostly_silent")
        self.assertEqual(silent.pitch_reason, "mostly_silent")
        comparison = compare_descriptors(silent, silent)
        self.assertIsNone(comparison.acoustic_distance)
        self.assertIsNone(comparison.pitch_class_distance)

    def test_missing_pitch_does_not_fabricate_pitch_similarity(self):
        loud = derive_descriptor(_extract_pcm(pcm([(16384, SAMPLE_RATE)])))
        quiet = derive_descriptor(_extract_pcm(pcm([(8192, SAMPLE_RATE)])))
        self.assertEqual(loud.pitch_reason, "pitch_not_available")
        result = compare_descriptors(loud, quiet)
        self.assertAlmostEqual(result.acoustic_distance, 3 * 0.25 / 7)
        self.assertIsNone(result.pitch_class_distance)

    def test_histogram_abstract_frequency_bins_and_rotation(self):
        acoustic = _extract_pcm(pcm([(8192, SAMPLE_RATE * 6)]))
        query = derive_descriptor(acoustic, observations({60: 8, 64: 4}, acoustic.sample_count))
        same = derive_descriptor(acoustic, observations({60: 8, 64: 4}, acoustic.sample_count))
        shifted = derive_descriptor(acoustic, observations({62: 8, 66: 4}, acoustic.sample_count))
        self.assertEqual(len(query.pitch_vector), PITCH_DIMENSIONS)
        self.assertEqual(query.eligible_pitch_frames, 12)
        self.assertEqual(query.total_pitch_frames, 12)
        self.assertAlmostEqual(query.pitch_vector[0], 2 / 3)
        self.assertAlmostEqual(query.pitch_vector[4], 1 / 3)
        self.assertAlmostEqual(sum(query.pitch_vector), 1)
        self.assertEqual(compare_descriptors(query, same).pitch_class_distance, 0)
        self.assertEqual(compare_descriptors(query, shifted).pitch_class_distance, 1)
        result = compare_descriptors(query, shifted, transposition_invariant=True)
        self.assertEqual(result.pitch_class_distance, 0)
        self.assertEqual(result.candidate_rotation, 10)
        self.assertEqual(result.acoustic_distance, 0)

    def test_sparse_single_class_and_non_bin_observations_abstain(self):
        acoustic = _extract_pcm(pcm([(8192, SAMPLE_RATE * 6)]))
        for histogram, reason in (
            ({60: 12}, "insufficient_pitch_class_diversity"),
            ({60: 9, 64: 1}, "insufficient_pitch_class_diversity"),
            ({60: 3, 64: 2}, "insufficient_pitch_class_evidence"),
            ({60.5: 8, 64.5: 4}, "insufficient_pitch_class_evidence"),
        ):
            with self.subTest(histogram=histogram):
                result = derive_descriptor(acoustic, observations(histogram, acoustic.sample_count))
                self.assertIsNone(result.pitch_vector)
                self.assertEqual(result.pitch_reason, reason)

    def test_low_coverage_abstention(self):
        acoustic = _extract_pcm(pcm([(8192, SAMPLE_RATE * 20)]))
        result = derive_descriptor(acoustic, observations({60: 4, 64: 4}, acoustic.sample_count))
        self.assertIsNone(result.pitch_vector)
        self.assertEqual(result.eligible_pitch_frames, 8)
        self.assertEqual(result.total_pitch_frames, 40)

    def test_mostly_silent_suppression(self):
        acoustic = _extract_pcm(pcm([(0, SAMPLE_RATE * 6)]))
        result = derive_descriptor(acoustic, observations({60: 8, 64: 4}, acoustic.sample_count))
        self.assertIsNone(result.pitch_vector)
        self.assertEqual(result.pitch_reason, "mostly_silent")

    def test_malformed_analysis_fails_closed(self):
        acoustic = _extract_pcm(pcm([(8192, SAMPLE_RATE * 6)]))
        pitch = observations({60: 8, 64: 4}, acoustic.sample_count)
        for value in (
            replace(acoustic, version="future"),
            replace(acoustic, sample_count=True),
            replace(acoustic, duration_seconds=float("nan")),
            replace(acoustic, windows=acoustic.windows[:-1]),
            replace(acoustic, overall=replace(acoustic.overall, rms=float("inf"))),
            replace(acoustic, windows=(replace(acoustic.windows[0], start_sample=1),) + acoustic.windows[1:]),
        ):
            with self.assertRaises(DescriptorError):
                derive_descriptor(value, pitch)
        for value in (
            replace(pitch, sample_count=pitch.sample_count + 1),
            replace(pitch, frames=pitch.frames[:-1]),
            replace(pitch, frames=(replace(pitch.frames[0], pitch_hz=float("nan")),) + pitch.frames[1:]),
            replace(pitch, frames=(replace(pitch.frames[0], periodicity=0.1),) + pitch.frames[1:]),
        ):
            with self.assertRaises(DescriptorError):
                derive_descriptor(acoustic, value)

    def test_malformed_descriptor_rejected(self):
        acoustic = _extract_pcm(pcm([(8192, SAMPLE_RATE * 6)]))
        desc = derive_descriptor(acoustic, observations({60: 8, 64: 4}, acoustic.sample_count))
        for invalid in (
            replace(desc, version="future"),
            replace(desc, acoustic_vector=(1.0,)),
            replace(desc, pitch_vector=(0.0,) * 12),
            replace(desc, pitch_vector=(float("nan"),) * 12),
            replace(desc, total_pitch_frames=10000),
            replace(desc, pitch_reason=[]),
        ):
            with self.assertRaises(DescriptorError):
                compare_descriptors(desc, invalid)
        with self.assertRaises(DescriptorError):
            compare_descriptors(desc, desc, transposition_invariant=1)


if __name__ == "__main__":
    unittest.main()
