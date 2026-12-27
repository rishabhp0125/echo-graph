from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import wave

from echograph.media_validation import validate_audio_file, validate_upload_metadata
from echograph.private_storage import (
    PrivateStorage, StorageCollisionError, StorageError, StorageSizeError,
)


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.storage = PrivateStorage(self.root)
        self.payload = b"not musical content; storage bytes only"

    def _persist(self, directory, name, key, payload=None):
        if payload is None:
            payload = self.payload
        self.storage.persist(
            directory, name, key,
            expected_size=len(payload),
            expected_sha256=sha256(payload).hexdigest(),
        )

    def test_physical_cap_counts_orphans_and_pending(self):
        orphan = self.root / uuid4().hex
        orphan.write_bytes(self.payload)
        orphan.chmod(0o400)
        pending = self.root / (".pending-" + uuid4().hex)
        pending.write_bytes(self.payload)
        pending.chmod(0o400)
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            with patch("echograph.private_storage.MAX_GLOBAL_RECORDINGS", 2):
                with self.assertRaises(StorageSizeError):
                    self._persist(directory, name, uuid4())
            with patch("echograph.private_storage.MAX_GLOBAL_RECORDING_BYTES", len(self.payload)*3-1):
                with self.assertRaises(StorageSizeError):
                    self._persist(directory, name, uuid4())
        self.assertEqual(orphan.read_bytes(), self.payload)
        self.assertEqual(pending.read_bytes(), self.payload)

    def test_stage_persist_original_and_idempotent_delete(self):
        key = uuid4()
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            self.assertEqual(directory.parent, self.root)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            path = directory / name
            self.assertEqual(path.stat().st_mode & 0o777, 0o400)
            self.assertEqual(path.read_bytes(), self.payload)
            self._persist(directory, name, key)
            self.assertEqual(path.read_bytes(), self.payload)
            self.assertEqual((self.root / key.hex).read_bytes(), self.payload)
            self.assertEqual((self.root / key.hex).stat().st_mode & 0o777, 0o400)
        self.assertEqual(list(self.root.iterdir()), [self.root / key.hex])
        self.storage.delete(key)
        self.storage.delete(key)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_stream_size_bounds_and_cleanup(self):
        class CheckedStream(BytesIO):
            def read(self, n=-1):
                assert 0 < n <= 65_536
                return super().read(n)

        with patch("echograph.private_storage.MAX_FILE_BYTES", 5):
            with self.storage.stage(CheckedStream(b"12345")) as (directory, name):
                self.assertEqual((directory / name).read_bytes(), b"12345")
            for payload in (b"", b"123456", b"1" * 65_537):
                with self.subTest(payload_size=len(payload)), self.assertRaises(StorageSizeError):
                    with self.storage.stage(CheckedStream(payload)):
                        self.fail("invalid bytes staged")
                self.assertEqual(list(self.root.iterdir()), [])

    def test_read_failure_and_context_failure_clean_up(self):
        class FailingStream:
            def read(self, n):
                raise OSError("secret-unsafe-path")

        with self.assertRaisesRegex(StorageError, "^Private staging unavailable$"):
            with self.storage.stage(FailingStream()):
                self.fail("failed read staged")
        self.assertEqual(list(self.root.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "downstream"):
            with self.storage.stage(BytesIO(self.payload)):
                raise ValueError("downstream")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_wrong_hash_and_size_no_partial_objects(self):
        for payload in (b"x" * len(self.payload), b"short"):
            with self.subTest(size=len(payload)):
                key = uuid4()
                with self.storage.stage(BytesIO(self.payload)) as (directory, name):
                    with self.assertRaises(StorageError):
                        self._persist(directory, name, key, payload)
                    self.assertEqual(list(self.root.iterdir()), [directory])
                self.assertEqual(list(self.root.iterdir()), [])

    def test_changed_staging_bytes_rejected(self):
        key = uuid4()
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            path = directory / name
            path.chmod(0o600)
            path.write_bytes(b"x" * len(self.payload))
            with self.assertRaises(StorageError):
                self._persist(directory, name, key)
            self.assertFalse((self.root / key.hex).exists())

    def test_collision_never_replaces_preexisting_object(self):
        key = uuid4()
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            self._persist(directory, name, key)
        other = b"different authorized bytes"
        with self.storage.stage(BytesIO(other)) as (directory, name):
            with self.assertRaises(StorageCollisionError):
                self._persist(directory, name, key, other)
        self.assertEqual(list(self.root.iterdir()), [self.root / key.hex])
        self.assertEqual((self.root / key.hex).read_bytes(), self.payload)

    def test_reject_symlink_collision_without_touching_target(self):
        destination = self.root / uuid4().hex
        target = self.root / "unrelated"
        target.write_bytes(b"keep this file")
        destination.symlink_to(target)
        from uuid import UUID
        key = UUID(destination.name)
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            with self.assertRaises(StorageCollisionError):
                self._persist(directory, name, key)
        with self.assertRaises(StorageError):
            self.storage.delete(key)
        self.assertTrue(destination.is_symlink())
        self.assertEqual(target.read_bytes(), b"keep this file")

    def test_reject_arbitrary_paths_stale_stages_and_invalid_keys(self):
        key = uuid4()
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            for wrong_dir, wrong_name in (
                (self.root, name), (directory / "..", name), (directory, "../secret"),
                (directory, "/etc/passwd"), (directory, "arbitrary"),
            ):
                with self.subTest(name=wrong_name), self.assertRaises(StorageError):
                    self._persist(wrong_dir, wrong_name, key)
            with self.assertRaises(StorageError):
                self._persist(directory, name, "../outside")
            with self.assertRaises(StorageError):
                self.storage.delete("../outside")
        with self.assertRaises(StorageError):
            self._persist(directory, name, key)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_symlink_stage_and_hardlinked_stage_file(self):
        outside = self.root / "unrelated"
        outside.write_bytes(self.payload)
        outside.chmod(0o400)
        for make_link in (os.symlink, os.link):
            with self.storage.stage(BytesIO(self.payload)) as (directory, name):
                path = directory / name
                path.unlink()
                make_link(outside, path)
                with self.assertRaises(StorageError):
                    self._persist(directory, name, uuid4())
            self.assertEqual(outside.read_bytes(), self.payload)
        self.assertEqual(list(self.root.iterdir()), [outside])

    def test_root_must_be_private_existing_canonical_directory(self):
        public = self.root / "public"
        public.mkdir(mode=0o755)
        link = self.root / "link"
        link.symlink_to(public, target_is_directory=True)
        for invalid in (public, self.root / "missing", Path("."), link):
            with self.subTest(root_kind=invalid.name), self.assertRaises(StorageError):
                PrivateStorage(invalid)
        self.root.chmod(0o755)
        try:
            with self.assertRaises(StorageError):
                with self.storage.stage(BytesIO(self.payload)):
                    self.fail("nonprivate directory reused")
        finally:
            self.root.chmod(0o700)

    def test_root_replacement_detected(self):
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        root = Path(parent.name).resolve() / "root"
        root.mkdir(mode=0o700)
        storage = PrivateStorage(root)
        root.rename(root.with_name("moved"))
        root.mkdir(mode=0o700)
        with self.assertRaises(StorageError):
            with storage.stage(BytesIO(self.payload)):
                self.fail("different root accepted")
        self.assertEqual(list(root.iterdir()), [])

    def _saved_object(self):
        key = uuid4()
        with self.storage.stage(BytesIO(self.payload)) as (directory, name):
            self._persist(directory, name, key)
        return key

    def _stage_saved(self, key, payload=None):
        if payload is None:
            payload = self.payload
        return self.storage.stage_object(
            key, expected_size=len(payload), expected_sha256=sha256(payload).hexdigest()
        )

    def test_stage_object_exact_private_copy_and_cleanup(self):
        key = self._saved_object()
        original = self.root / key.hex
        before = original.stat()
        with self._stage_saved(key) as (directory, name):
            copy = directory / name
            self.assertNotEqual(copy, original)
            self.assertNotEqual(copy.stat().st_ino, before.st_ino)
            self.assertEqual(copy.read_bytes(), self.payload)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(copy.stat().st_mode & 0o777, 0o400)
        self.assertFalse(directory.exists())
        self.assertEqual(list(self.root.iterdir()), [original])
        self.assertEqual(original.read_bytes(), self.payload)
        self.assertEqual(original.stat().st_ino, before.st_ino)
        self.assertEqual(original.stat().st_mtime_ns, before.st_mtime_ns)

        with self.assertRaisesRegex(RuntimeError, "analysis failed"):
            with self._stage_saved(key) as (directory, name):
                raise RuntimeError("analysis failed")
        self.assertFalse(directory.exists())
        self.assertEqual(list(self.root.iterdir()), [original])

    def test_stage_object_invalid_metadata_or_missing_object(self):
        key = self._saved_object()
        digest = sha256(self.payload).hexdigest()
        for wrong_key, size, expected_hash in (
            ("../secret", len(self.payload), digest),
            (uuid4(), len(self.payload), digest),
            (key, True, digest), (key, 0, digest), (key, 20*1024*1024 + 1, digest),
            (key, len(self.payload), "x" * 64), (key, len(self.payload), None),
            (key, len(self.payload) - 1, digest), (key, len(self.payload), "0" * 64),
        ):
            with self.subTest(size=size), self.assertRaises(StorageError):
                with self.storage.stage_object(
                    wrong_key, expected_size=size, expected_sha256=expected_hash,
                ):
                    self.fail("invalid reference reached analysis")
            self.assertEqual(list(self.root.iterdir()), [self.root / key.hex])

    def test_stage_object_mutated_original_rejected_without_deletion(self):
        key = self._saved_object()
        path = self.root / key.hex
        path.chmod(0o600)
        changed = b"x" * len(self.payload)
        path.write_bytes(changed)
        path.chmod(0o400)
        with self.assertRaisesRegex(StorageError, "^Private object verification failed$"):
            with self._stage_saved(key):
                self.fail("corrupt object reached analysis")
        self.assertEqual(list(self.root.iterdir()), [path])
        self.assertEqual(path.read_bytes(), changed)

    def test_stage_object_rejects_nonregular_linked_or_public_object(self):
        key = self._saved_object()
        path = self.root / key.hex
        target = self.root / "unrelated"
        path.rename(target)
        for make_entry, remove_entry in (
            (lambda: path.symlink_to(target), path.unlink),
            (lambda: os.link(target, path), path.unlink),
            (lambda: os.mkfifo(path, 0o600), path.unlink),
            (lambda: path.mkdir(mode=0o700), path.rmdir),
        ):
            with self.subTest(entry_type=str(make_entry)):
                make_entry()
                with self.assertRaises(StorageError):
                    with self._stage_saved(key):
                        self.fail("invalid object reached analysis")
                remove_entry()
                self.assertEqual(target.read_bytes(), self.payload)
        target.rename(path)
        path.chmod(0o644)
        with self.assertRaises(StorageError):
            with self._stage_saved(key):
                self.fail("public object reached analysis")
        self.assertEqual(path.read_bytes(), self.payload)

    def test_stage_capacity_is_shared_and_counts_abandoned_stages(self):
        key = self._saved_object()
        other = PrivateStorage(self.root)
        abandoned = self.root / ("stage-" + uuid4().hex)
        abandoned.mkdir(mode=0o700)
        with patch("echograph.private_storage._MAX_STAGES", 2):
            with self._stage_saved(key) as (directory, name):
                with self.assertRaises(StorageSizeError):
                    with other.stage(BytesIO(self.payload)):
                        self.fail("excess stage created")
                with self.assertRaises(StorageSizeError):
                    with other.stage_object(
                        key, expected_size=len(self.payload),
                        expected_sha256=sha256(self.payload).hexdigest(),
                    ):
                        self.fail("excess analysis stage created")
                self.assertCountEqual(list(self.root.iterdir()), [self.root / key.hex, abandoned, directory])
        self.assertCountEqual(list(self.root.iterdir()), [self.root / key.hex, abandoned])
        # Cleanup of abandoned stages is still a separate operator/reconciliation task.

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg unavailable")
    def test_validator_and_storage_preserve_nonmusical_silence(self):
        wav = BytesIO()
        with wave.open(wav, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(16000)
            output.writeframes(b"\0" * 3200)
        wav.seek(0)
        original = wav.getvalue()
        metadata = validate_upload_metadata(
            filename="fixture.wav", content_type="audio/wav", title="Nonmusical fixture", authorized=True
        )
        key = uuid4()
        with self.storage.stage(wav) as (directory, name):
            verified = validate_audio_file(directory, name, metadata)
            self.storage.persist(
                directory, name, key,
                expected_size=verified.size_bytes, expected_sha256=verified.sha256_hex,
            )
        self.assertEqual((self.root / key.hex).read_bytes(), original)
        with self.storage.stage_object(
            key, expected_size=verified.size_bytes, expected_sha256=verified.sha256_hex,
        ) as (directory, name):
            self.assertEqual(validate_audio_file(directory, name, metadata), verified)
        self.assertFalse(directory.exists())
        self.assertEqual(list(self.root.iterdir()), [self.root / key.hex])


if __name__ == "__main__":
    unittest.main()
