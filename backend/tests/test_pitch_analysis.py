"""Analysis tests use only mathematical nonmusical calibration arrays."""
from array import array
import random
import sys
import unittest

from echograph.pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, MAX_SECONDS, PITCH_VERSION, SAMPLE_RATE,
    PitchAnalysisError, PitchFrame, _tonic_evidence, analyze_pitch_pcm,
)


def pcm(values):
    samples = array("h", values)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


def calibration(period, count=FRAME_SAMPLES):
    # An arbitrary repeating integer staircase, a nonmusical periodic
    # calibration array; not an audio file or composed recording.
    return pcm((i % period) * 200 - period * 100 for i in range(count))


class PitchAnalysisTests(unittest.TestCase):
    def test_periodicity_calibration_estimate_and_determinism(self):
        raw = calibration(37)
        result = analyze_pitch_pcm(raw)
        self.assertEqual(result.version, PITCH_VERSION)
        self.assertEqual(len(result.frames), 1)
        frame = result.frames[0]
        self.assertEqual((frame.start_sample, frame.end_sample), (0, FRAME_SAMPLES))
        self.assertAlmostEqual(frame.pitch_hz, SAMPLE_RATE / 37, delta=2)
        self.assertGreater(frame.periodicity, 0.9)
        self.assertIsNone(frame.reason)
        self.assertEqual(result, analyze_pitch_pcm(raw))
        self.assertIsNone(result.tonic_hint)

    def test_silence_constant_dc_and_quiet_variation_abstain(self):
        for raw in (pcm([0] * FRAME_SAMPLES), pcm([8000] * FRAME_SAMPLES),
                    pcm((i % 37) - 18 for i in range(FRAME_SAMPLES))):
            frame = analyze_pitch_pcm(raw).frames[0]
            self.assertIsNone(frame.pitch_hz)
            self.assertEqual(frame.reason, "low_ac_energy")
            self.assertIsNone(frame.periodicity)

    def test_seeded_nonperiodic_noise_abstains(self):
        rng = random.Random(991)
        raw = pcm(rng.randrange(-10000, 10000) for _ in range(FRAME_SAMPLES))
        frame = analyze_pitch_pcm(raw).frames[0]
        self.assertIsNone(frame.pitch_hz)
        self.assertEqual(frame.reason, "weak_periodicity")

    def test_nonstationary_impulse_and_clipping_abstain(self):
        impulse = [0] * FRAME_SAMPLES
        impulse[20] = 20000
        self.assertEqual(analyze_pitch_pcm(pcm(impulse)).frames[0].reason,
                         "nonstationary_energy")
        clipping = pcm(32767 if i % 30 < 15 else -32768 for i in range(FRAME_SAMPLES))
        self.assertEqual(analyze_pitch_pcm(clipping).frames[0].reason, "clipping")

    def test_outside_band_period_rejected_not_octave_multiple(self):
        # Larger amplitude at short period maintains sufficient AC energy.
        raw = pcm((i % 7) * 3000 - 9000 for i in range(FRAME_SAMPLES))
        frame = analyze_pitch_pcm(raw).frames[0]
        self.assertIsNone(frame.pitch_hz)
        self.assertEqual(frame.reason, "outside_supported_range")

    def test_sparse_timestamps_and_incomplete_tail(self):
        result = analyze_pitch_pcm(calibration(37, 2 * HOP_SAMPLES + FRAME_SAMPLES - 1))
        self.assertEqual(len(result.frames), 2)
        self.assertEqual([f.start_sample for f in result.frames], [0, HOP_SAMPLES])
        self.assertEqual(result.hop_samples, HOP_SAMPLES)
        self.assertEqual(result.sample_count, 2 * HOP_SAMPLES + FRAME_SAMPLES - 1)
        short = analyze_pitch_pcm(pcm([0] * (FRAME_SAMPLES - 1)))
        self.assertEqual(short.reason, "recording_too_short")
        self.assertEqual(short.frames, ())

    def test_input_boundaries(self):
        for value in (None, bytearray(2), b"", b"x", bytes(MAX_SECONDS * SAMPLE_RATE * 2 + 2)):
            with self.assertRaisesRegex(PitchAnalysisError, "^Invalid decoded pitch input$"):
                analyze_pitch_pcm(value)

    def test_stationary_calibration_is_not_tonic_evidence(self):
        result = analyze_pitch_pcm(calibration(37, 6 * SAMPLE_RATE))
        self.assertEqual(len(result.frames), 12)
        self.assertIsNone(result.tonic_hint)
        self.assertIn(result.tonic_reason, {"insufficient_class_evidence", "insufficient_class_diversity"})


class TonicEvidenceTests(unittest.TestCase):
    def observations(self, histogram):
        # Abstract measurement records, not generated audio. Frequency bins
        # are used only to exercise decision thresholds, no melody sequence.
        frames = []
        for midi, count in histogram.items():
            hz = 440.0 * 2 ** ((midi - 69) / 12)
            for _ in range(count):
                start = len(frames) * HOP_SAMPLES
                frames.append(PitchFrame(start, start + FRAME_SAMPLES, hz, 0.95, None))
        return tuple(frames)

    def test_dominant_class_hint_reports_evidence_only(self):
        hint, reason = _tonic_evidence(self.observations({60: 9, 64: 3, 67: 3}))
        self.assertIsNone(reason)
        self.assertEqual(hint.pitch_class, 0)
        self.assertEqual((hint.supporting_frames, hint.eligible_frames), (9, 15))
        self.assertAlmostEqual(hint.share, 0.60)
        self.assertAlmostEqual(hint.margin, 0.40)

    def test_ambiguous_withholds_hint(self):
        hint, reason = _tonic_evidence(self.observations({60: 5, 64: 5, 67: 5}))
        self.assertIsNone(hint)
        self.assertEqual(reason, "ambiguous_class_evidence")

    def test_diversity_microtonal_and_sparse_coverage_withhold_hint(self):
        for histogram, expected in (
            ({60: 12}, "insufficient_class_diversity"),
            ({60.5: 12}, "insufficient_class_evidence"),
            ({60: 4, 64: 3, 67: 3}, "insufficient_periodic_observations"),
        ):
            self.assertEqual(_tonic_evidence(self.observations(histogram)), (None, expected))


if __name__ == "__main__":
    unittest.main()
