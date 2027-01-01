"""Mock-only hosted ingestion tests: no provider I/O, audio, or database."""
from dataclasses import replace
from hashlib import sha256
import unittest
from unittest.mock import Mock, call
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from echograph.hosted_ingestion import HostedRecordingIngestion
from echograph.hosted_upload_reservations import HostedUploadReservation
from echograph.media_validation import AudioValidation, MAX_DURATION_SECONDS, MAX_FILE_BYTES, UploadMetadata
from echograph.private_storage import StorageCollisionError, StorageError
from echograph.recording_contract import RecordingAccessDenied, RecordingQuotaExceeded


_PRINCIPAL = UUID("11111111-1111-4111-8111-111111111111")
_WORKSPACE = UUID("22222222-2222-4222-8222-222222222222")
_KEY = UUID("33333333-3333-4333-8333-333333333333")
_TOKEN = UUID("44444444-4444-4444-8444-444444444444")
_RECORDING = UUID("55555555-5555-4555-8555-555555555555")
# This is not an audio fixture: the prior trusted media-validation boundary
# is represented by AudioValidation. The test checks orchestration only.
_BYTES = b"mock-unrelated-bytes-for-digest-check"
_SIZE = len(_BYTES)
_DIGEST = sha256(_BYTES).hexdigest()
_METADATA = UploadMetadata("authorized.wav", "audio/wav", "Authorized", True)
_VALIDATED = AudioValidation(_SIZE, _DIGEST, 1.0, 16000, 1, "pcm_s16le", "wav")
_TICKET = HostedUploadReservation(_PRINCIPAL, _WORKSPACE, _KEY, _TOKEN, _SIZE, _DIGEST)


class HostedIngestionTests(unittest.TestCase):
    def setUp(self):
        self.steps = Mock()
        self.reservations = Mock(spec=["reserve", "begin", "promote", "cancel_unstarted", "mark_quiescent_verified"])
        self.transport = Mock(spec=["upload_verified", "read_verified", "erase_confirmed"])
        self.steps.attach_mock(self.reservations, "reservations")
        self.steps.attach_mock(self.transport, "transport")
        self.reservations.reserve.return_value = _TICKET
        self.reservations.begin.return_value = True
        self.transport.upload_verified.return_value = None
        self.transport.read_verified.return_value = _BYTES
        self.reservations.mark_quiescent_verified.return_value = True
        self.reservations.promote.return_value = _RECORDING
        self.ingestion = HostedRecordingIngestion(self.reservations, self.transport)
        self.expected = [
            call.reservations.reserve(_PRINCIPAL, _WORKSPACE, _VALIDATED),
            call.reservations.begin(_TICKET),
            call.transport.upload_verified(_KEY, _BYTES, expected_size=_SIZE, expected_sha256=_DIGEST),
            call.transport.read_verified(_KEY, expected_size=_SIZE, expected_sha256=_DIGEST),
            call.reservations.mark_quiescent_verified(_TICKET),
            call.reservations.promote(_TICKET, _METADATA, _VALIDATED),
        ]

    def ingest(self, **changes):
        inputs = dict(principal_id=_PRINCIPAL, workspace_id=_WORKSPACE,
                      metadata=_METADATA, validated=_VALIDATED, content=_BYTES)
        inputs.update(changes)
        return self.ingestion.ingest(**inputs)

    def assert_failed_at(self, count, error=StorageError):
        with self.assertRaises(error):
            self.ingest()
        self.assertEqual(self.steps.mock_calls, self.expected[:count])
        self.reservations.cancel_unstarted.assert_not_called()
        self.transport.erase_confirmed.assert_not_called()

    def test_success_uses_ticket_key_and_promotes_only_after_verified_read(self):
        self.assertEqual(self.ingest(), _RECORDING)
        self.assertEqual(self.steps.mock_calls, self.expected)
        self.reservations.cancel_unstarted.assert_not_called()
        self.transport.erase_confirmed.assert_not_called()

    def test_rejects_invalid_input_before_reserving_or_network_io(self):
        cases = (
            {"principal_id": str(_PRINCIPAL)},
            {"workspace_id": None},
            {"metadata": replace(_METADATA, authorized=False)},
            {"metadata": replace(_METADATA, filename="../outside.wav")},
            {"metadata": replace(_METADATA, content_type="audio/mpeg")},
            {"metadata": replace(_METADATA, title="bad\ncontrol")},
            {"validated": replace(_VALIDATED, size_bytes=0)},
            {"validated": replace(_VALIDATED, size_bytes=MAX_FILE_BYTES + 1)},
            {"validated": replace(_VALIDATED, size_bytes=_SIZE + 1)},
            {"validated": replace(_VALIDATED, sha256_hex="a" * 64)},
            {"validated": replace(_VALIDATED, duration_seconds=float("nan"))},
            {"validated": replace(_VALIDATED, duration_seconds=MAX_DURATION_SECONDS + 1)},
            {"validated": replace(_VALIDATED, sample_rate=1)},
            {"validated": replace(_VALIDATED, channels=0)},
            {"validated": replace(_VALIDATED, codec="mp3")},
            {"validated": replace(_VALIDATED, format="mp3")},
            {"content": bytearray(_BYTES)},
            {"content": _BYTES[:-1] + b"!"},
        )
        for index, changes in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises((ValueError, StorageError)):
                    self.ingest(**changes)
                self.assertEqual(self.steps.mock_calls, [])

    def test_reserve_denied_or_quota_exhaustion_never_starts_upload(self):
        for error in (RecordingAccessDenied("Recording access denied"),
                      RecordingQuotaExceeded("Recording allocation limit reached")):
            with self.subTest(error=type(error).__name__):
                self.steps.reset_mock()
                self.reservations.reserve.side_effect = error
                self.assert_failed_at(1, type(error))

    def test_mismatched_reservation_ticket_never_starts_upload(self):
        for ticket in (replace(_TICKET, workspace_id=_PRINCIPAL),
                       replace(_TICKET, sha256_hex="0" * 64), None):
            with self.subTest(ticket_type=type(ticket).__name__):
                self.steps.reset_mock()
                self.reservations.reserve.return_value = ticket
                self.assert_failed_at(1)

    def test_begin_false_leaves_reservation_and_never_starts_upload(self):
        self.reservations.begin.return_value = False
        self.assert_failed_at(2)

    def test_begin_exception_leaves_reservation_and_never_starts_upload(self):
        self.reservations.begin.side_effect = StorageError("Begin outcome uncertain")
        self.assert_failed_at(2)

    def test_upload_failure_or_collision_stops_without_cleanup_or_retry(self):
        for error in (StorageError("Upload outcome uncertain"),
                      StorageCollisionError("Object already exists")):
            with self.subTest(error=type(error).__name__):
                self.steps.reset_mock()
                self.transport.upload_verified.side_effect = error
                self.assert_failed_at(3, type(error))

    def test_read_failure_stops_without_cleanup_or_retry(self):
        self.transport.read_verified.side_effect = StorageError("Read not verified")
        self.assert_failed_at(4)

    def test_read_content_mismatch_stops_without_promoting(self):
        # Require the exact immutable bytes, not merely a successful call.
        self.transport.upload_verified.return_value = None
        for bad_read in (_BYTES[:-1] + b"!", bytearray(_BYTES), None):
            with self.subTest(result_type=type(bad_read).__name__):
                self.steps.reset_mock()
                self.transport.read_verified.return_value = bad_read
                self.assert_failed_at(4)

    def test_promotion_exception_never_retries_or_erases_possible_live_recording(self):
        for error in (RecordingAccessDenied("Recording access denied"),
                      StorageError("Promotion outcome uncertain")):
            with self.subTest(error=type(error).__name__):
                self.steps.reset_mock()
                self.reservations.promote.side_effect = error
                self.assert_failed_at(6, type(error))


    def test_completion_fence_failure_never_promotes_or_retries(self):
        self.reservations.mark_quiescent_verified.return_value = False
        self.assert_failed_at(5)
        self.steps.reset_mock()
        self.reservations.mark_quiescent_verified.side_effect = SQLAlchemyError("private-db-detail")
        self.assert_failed_at(5)

    def test_database_commit_error_is_sanitized_and_never_retried(self):
        self.reservations.promote.side_effect = SQLAlchemyError("private-db-detail")
        with self.assertRaises(StorageError) as failure:
            self.ingest()
        self.assertNotIn("private-db-detail", str(failure.exception))
        self.assertEqual(self.steps.mock_calls, self.expected)
        self.transport.erase_confirmed.assert_not_called()
        self.reservations.cancel_unstarted.assert_not_called()


if __name__ == "__main__":
    unittest.main()
