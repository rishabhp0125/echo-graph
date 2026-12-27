"""Real nonsong decoder fixtures; no music or external recording source."""
from array import array
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from echograph.audio_features import (
    AudioFeatureError, FEATURE_VERSION, extract_audio_features, extract_audio_and_pitch,
)
from echograph.media_validation import validate_audio_file, validate_upload_metadata


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
class AudioFeatureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.name = "server-id"
        self.path = self.directory / self.name
        self.metadata = validate_upload_metadata(
            filename="fixture.wav", content_type="audio/wav",
            title="Nonmusical test", authorized=True,
        )

    def fixture(self, blocks, *, rate=8000, channels=1):
        # Each block is constant DC or silence: a nonmusical calibration input.
        # No protected or composed recordings are generated or stored.
        samples = array("h")
        for value, count in blocks:
            samples.extend(array("h", [value]) * count)
        if sys.byteorder != "little":
            samples.byteswap()
        with wave.open(str(self.path), "wb") as sink:
            sink.setnchannels(channels)
            sink.setsampwidth(2)
            sink.setframerate(rate)
            sink.writeframes(samples.tobytes())
        return validate_audio_file(self.directory, self.name, self.metadata)

    def test_silent_short_recording_real_decode_and_immutable_source(self):
        validation = self.fixture([(0, 4000)])
        before = self.path.read_bytes()
        output = extract_audio_features(self.directory, self.name, validation)
        self.assertEqual(output.version, FEATURE_VERSION)
        self.assertEqual(output.sample_rate, 8000)
        self.assertEqual(output.sample_count, 4000)
        self.assertEqual(output.duration_seconds, 0.5)
        self.assertEqual(output.overall.rms, 0)
        self.assertEqual(output.overall.peak, 0)
        self.assertEqual(output.overall.silence_fraction, 1)
        self.assertEqual(len(output.windows), 1)
        self.assertEqual(output.windows[0].end_seconds, 0.5)
        self.assertEqual(before, self.path.read_bytes())

    def test_nonmusical_calibration_amplitude_and_overlapping_windows(self):
        validation = self.fixture([(0, 8000), (16384, 8000), (0, 4000)])
        result = extract_audio_features(self.directory, self.name, validation)
        self.assertEqual(result.sample_count, 20000)
        self.assertAlmostEqual(result.overall.rms, 0.5 * (0.4 ** 0.5), places=6)
        self.assertEqual(result.overall.peak, 0.5)
        self.assertAlmostEqual(result.overall.silence_fraction, 0.6)
        self.assertEqual([(w.start_sample, w.end_sample) for w in result.windows],
                         [(0, 16000), (8000, 20000)])
        self.assertEqual(result.windows[0].stats.silence_fraction, 0.5)
        self.assertAlmostEqual(result.windows[1].stats.silence_fraction, 1 / 3)
        self.assertEqual(result, extract_audio_features(self.directory, self.name, validation))

    def test_combined_analysis_reuses_one_verified_decode(self):
        validation = self.fixture([(0, 4000), (8000, 4000)])
        from echograph.audio_features import _run_bounded
        with patch("echograph.audio_features._run_bounded", wraps=_run_bounded) as decode:
            acoustic, pitch = extract_audio_and_pitch(self.directory, self.name, validation)
            self.assertEqual(decode.call_count, 1)
        self.assertEqual(acoustic.sample_count, pitch.sample_count)
        self.assertEqual(len(pitch.frames), 2)
        self.assertTrue(all(frame.pitch_hz is None for frame in pitch.frames))
        self.assertIsNone(pitch.tonic_hint)
        self.assertEqual(acoustic, extract_audio_features(self.directory, self.name, validation))

    def test_supported_decoder_resamples_input(self):
        validation = self.fixture([(0, 12000)], rate=24000)
        result = extract_audio_features(self.directory, self.name, validation)
        self.assertEqual(result.sample_count, 4000)
        self.assertEqual(result.duration_seconds, 0.5)

    def test_exact_boundary_no_redundant_tail(self):
        validation = self.fixture([(0, 16000)])
        result = extract_audio_features(self.directory, self.name, validation)
        self.assertEqual(len(result.windows), 1)
        self.assertEqual(result.windows[0].end_seconds, 2.0)

    def test_changed_same_size_fails_before_decode(self):
        validation = self.fixture([(0, 4000)])
        raw = bytearray(self.path.read_bytes())
        raw[-2] = 1
        self.path.write_bytes(raw)
        with patch("echograph.audio_features._run_bounded") as decode:
            with self.assertRaises(AudioFeatureError):
                extract_audio_features(self.directory, self.name, validation)
            decode.assert_not_called()

    def test_unvalidated_invalid_duration_and_malformed_validation(self):
        validation = self.fixture([(0, 4000)])
        for record in (None, replace(validation, sha256_hex="garbage"),
                       replace(validation, codec=[]), replace(validation, duration_seconds=float("nan")),
                       replace(validation, duration_seconds=1.0)):
            with self.subTest(record_type=type(record)), self.assertRaises(AudioFeatureError):
                extract_audio_features(self.directory, self.name, record)

    def test_private_regular_file_boundary(self):
        validation = self.fixture([(0, 4000)])
        (self.directory / "symbolic").symlink_to(self.path)
        os.link(self.path, self.directory / "hardlink")
        os.mkfifo(self.directory / "fifo")
        for name in ("../outside", "/etc/passwd", "symbolic", "hardlink", "fifo", "missing"):
            with self.subTest(name=name), self.assertRaises(AudioFeatureError) as error:
                extract_audio_features(self.directory, name, validation)
            self.assertNotIn(str(self.directory), str(error.exception))
        self.directory.chmod(0o755)
        with self.assertRaises(AudioFeatureError):
            extract_audio_features(self.directory, self.name, validation)

    def test_decode_timeout_fails_generically(self):
        validation = self.fixture([(0, 4000)])
        with patch("echograph.audio_features._DECODE_TIMEOUT", 0):
            with self.assertRaisesRegex(AudioFeatureError, "^Recording analysis unavailable$"):
                extract_audio_features(self.directory, self.name, validation)


if __name__ == "__main__":
    unittest.main()
