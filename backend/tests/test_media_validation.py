import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import wave

from echograph.media_validation import (
    MAX_FILE_BYTES, MediaValidationError, validate_audio_file, validate_upload_metadata,
)


def metadata(**overrides):
    values = dict(filename="fixture.wav", content_type="audio/wav", title="Test fixture", authorized=True)
    values.update(overrides)
    return validate_upload_metadata(**values)


class MetadataTests(unittest.TestCase):
    def test_safe_metadata(self):
        item = metadata(filename="Instrument take.WAV", content_type="Audio/WAV", title=" Take ")
        self.assertTrue(item.authorized)
        self.assertEqual(item.title, "Take")
        self.assertEqual(item.content_type, "audio/wav")

    def test_reject_unconfirmed_rights_and_malformed_metadata(self):
        for kwargs in (
            {"authorized": False}, {"authorized": "true"}, {"authorized": 1},
            {"filename": "../private.wav"}, {"filename": "C:\\private.wav"},
            {"filename": ".hidden.wav"}, {"filename": "bad\x00.wav"},
            {"filename": "hidden\u202efile.wav"}, {"filename": "not-audio.exe"},
            {"filename": "a" * 161 + ".wav"}, {"title": " "}, {"title": "x" * 121},
            {"title": "a\nb"}, {"content_type": "text/plain"},
        ):
            with self.subTest(variants=tuple(kwargs)), self.assertRaises(MediaValidationError):
                metadata(**kwargs)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg toolchain unavailable")
class ActualDecodeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.name = "generated-upload-id"
        self.path = self.directory / self.name

    def create_silence(self, duration=0.5, rate=16000, channels=1):
        # Nonmusical all-zero PCM data; no existing audio or generated music.
        with wave.open(str(self.path), "wb") as sink:
            sink.setnchannels(channels)
            sink.setsampwidth(2)
            sink.setframerate(rate)
            sink.writeframes(b"\0" * (int(duration * rate) * 2 * channels))

    def test_actual_decode_and_hash(self):
        self.create_silence()
        original = self.path.read_bytes()
        result = validate_audio_file(self.directory, self.name, metadata())
        self.assertEqual(result.size_bytes, len(original))
        self.assertEqual(result.sha256_hex, hashlib.sha256(original).hexdigest())
        self.assertEqual(result.duration_seconds, 0.5)
        self.assertEqual((result.sample_rate, result.channels, result.codec, result.format),
                         (16000, 1, "pcm_s16le", "wav"))
        self.assertEqual(self.path.read_bytes(), original)

    def test_reject_malformed_and_mislabeled_bytes(self):
        self.path.write_bytes(b"not audio")
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())
        self.create_silence()
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name,
                                metadata(filename="fixture.mp3", content_type="audio/mpeg"))

    def test_reject_truncated_audio(self):
        self.create_silence()
        self.path.write_bytes(self.path.read_bytes()[:-123])
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())

    def test_reject_file_size_bounds(self):
        self.path.touch()
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())
        with self.path.open("wb") as output:
            output.truncate(MAX_FILE_BYTES + 1)
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())

    def test_reject_actual_decoded_duration_over_cap(self):
        self.create_silence(duration=1.1)
        # Lower only the byte cap to keep this real decoding check tiny.
        with patch("echograph.media_validation._MAX_DECODE_BYTES", 16000):
            with self.assertRaises(MediaValidationError):
                validate_audio_file(self.directory, self.name, metadata())

    def test_reject_unsupported_stream_parameters(self):
        self.create_silence(channels=3)
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())
        self.create_silence(rate=96000)
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory, self.name, metadata())

    def test_reject_nonregular_linked_and_outside_files(self):
        self.create_silence()
        (self.directory / "linked").symlink_to(self.path)
        os.link(self.path, self.directory / "hardlinked")
        os.mkfifo(self.directory / "fifo")
        (self.directory / "subdir").mkdir()
        for name in ("../outside", "/etc/passwd", "linked", "hardlinked", "fifo", "subdir", "missing"):
            with self.subTest(name=name), self.assertRaises(MediaValidationError):
                validate_audio_file(self.directory, name, metadata())
        with self.assertRaises(MediaValidationError):
            validate_audio_file(self.directory / "subdir" / "..", self.name, metadata())

    def test_timeout_is_generic(self):
        self.create_silence()
        with patch("echograph.media_validation._PROBE_TIMEOUT", 0):
            with self.assertRaisesRegex(MediaValidationError, "^Recording validation timed out$"):
                validate_audio_file(self.directory, self.name, metadata())

    def test_error_does_not_reveal_filename_or_path(self):
        self.path.write_bytes(b"malformed")
        with self.assertRaises(MediaValidationError) as error:
            validate_audio_file(self.directory, self.name, metadata(filename="sensitive-take.wav"))
        self.assertNotIn("sensitive", str(error.exception))
        self.assertNotIn(str(self.path), str(error.exception))


if __name__ == "__main__":
    unittest.main()
