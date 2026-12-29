"""Exercise the bounded hosted worker path without provider traffic."""
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import wave

from echograph.analysis_worker import Outcome, process_next_hosted
from echograph.hosted_adapter import HostedReadStaging
from echograph.job_contract import FailureCode, JobLease
from echograph.media_validation import validate_audio_file, validate_upload_metadata
from echograph.private_storage import PrivateStorage


def silence(samples=8000):
    out = BytesIO()
    with wave.open(out, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(8000)
        sink.writeframes(bytes(2 * samples))
    return out.getvalue()


class HostedWorkerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.storage = PrivateStorage(self.root)
        self.raw = silence()
        metadata = validate_upload_metadata(filename="fixture.wav", title="Fixture",
                                            content_type="audio/wav", authorized=True)
        with self.storage.stage(BytesIO(self.raw)) as (directory, name):
            validation = validate_audio_file(directory, name, metadata)
        self.source = SimpleNamespace(object_key=uuid4(), validation=validation)
        self.lease = JobLease(uuid4(), uuid4(), uuid4(), uuid4(), 1, datetime.now(timezone.utc))
        self.transport = Mock()
        self.transport.read_verified.return_value = self.raw
        self.staging = HostedReadStaging(self.transport, self.storage)
        self.jobs, self.results = Mock(), Mock()
        self.jobs.claim_next.return_value = self.lease
        self.jobs.fail.return_value = True
        self.results.get_input.return_value = self.source
        self.results.complete.return_value = True

    def run_one(self):
        result = process_next_hosted(self.jobs, self.results, self.staging)
        self.assertEqual(list(self.root.iterdir()), [])
        self.jobs.claim_next.assert_called_once_with()
        return result

    def test_actual_silence_decode_and_exact_lease(self):
        self.assertEqual(self.run_one(), Outcome.SUCCEEDED)
        self.transport.read_verified.assert_called_once_with(
            self.source.object_key,
            expected_size=self.source.validation.size_bytes,
            expected_sha256=self.source.validation.sha256_hex)
        self.assertEqual(self.results.get_input.call_count, 4)
        self.assertTrue(all(call.args == (self.lease,) for call in self.results.get_input.call_args_list))
        lease, acoustic, pitch = self.results.complete.call_args.args
        self.assertIs(lease, self.lease)
        self.assertEqual(acoustic.sample_count, 8000)
        self.assertEqual(acoustic.overall.silence_fraction, 1.0)
        self.assertTrue(all(frame.pitch_hz is None for frame in pitch.frames))
        self.jobs.fail.assert_not_called()

    def test_idle_and_reject_unbound_staging(self):
        self.assertEqual(process_next_hosted(self.jobs, self.results, self.storage), Outcome.UNAVAILABLE)
        self.jobs.claim_next.assert_not_called()
        self.jobs.claim_next.return_value = None
        self.assertEqual(self.run_one(), Outcome.IDLE)
        self.results.get_input.assert_not_called()
        self.transport.read_verified.assert_not_called()

    def test_revoked_before_download(self):
        self.results.get_input.side_effect = [self.source, None]
        with patch("echograph.analysis_worker.extract_audio_and_pitch") as decode:
            self.assertEqual(self.run_one(), Outcome.FAILURE_RECORDED)
            decode.assert_not_called()
        self.transport.read_verified.assert_not_called()
        self.results.complete.assert_not_called()

    def test_revoked_after_download(self):
        self.results.get_input.side_effect = [self.source, self.source, None]
        with patch("echograph.analysis_worker.extract_audio_and_pitch") as decode:
            self.assertEqual(self.run_one(), Outcome.FAILURE_RECORDED)
            decode.assert_not_called()
        self.transport.read_verified.assert_called_once()
        self.results.complete.assert_not_called()

    def test_revoked_pre_decode_even_after_staging_check(self):
        self.results.get_input.side_effect = [self.source, self.source, self.source, None]
        with patch("echograph.analysis_worker.extract_audio_and_pitch") as decode:
            self.assertEqual(self.run_one(), Outcome.FAILURE_RECORDED)
            decode.assert_not_called()
        self.jobs.fail.assert_called_once_with(self.lease, FailureCode.PROCESSING_FAILED, retryable=False)
        self.results.complete.assert_not_called()

    def test_bad_bytes_never_decoded_or_published(self):
        self.transport.read_verified.return_value = self.raw[:-1] + b"x"
        with patch("echograph.analysis_worker.extract_audio_and_pitch") as decode:
            self.assertEqual(self.run_one(), Outcome.FAILURE_RECORDED)
            decode.assert_not_called()
        self.jobs.fail.assert_called_once_with(self.lease, FailureCode.PROCESSING_FAILED, retryable=True)
        self.results.complete.assert_not_called()

    def test_superseded_at_publication(self):
        self.results.complete.return_value = False
        self.jobs.fail.return_value = False
        self.assertEqual(self.run_one(), Outcome.SUPERSEDED)
        self.results.complete.assert_called_once()
        self.jobs.fail.assert_called_once_with(self.lease, FailureCode.PROCESSING_FAILED, retryable=False)

    def test_ambiguous_commit_never_immediately_retried(self):
        self.results.complete.side_effect = RuntimeError("private database detail")
        self.assertEqual(self.run_one(), Outcome.UNAVAILABLE)
        self.results.complete.assert_called_once()
        self.jobs.fail.assert_not_called()


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class HostedWorkerDBTests(unittest.TestCase):
    def test_durable_result_and_deletion_during_fake_download(self):
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from echograph.deletion_store import DeletionStore
        from echograph.job_store import JobStore, WorkerJobStore
        from echograph.recording_store import RecordingStore
        from echograph.result_store import ResultStore, WorkerResultStore
        from echograph.workspace_store import WorkspaceStore

        url = make_url(os.environ["TEST_DATABASE_URL"])
        if (url.drivername != "postgresql+psycopg" or url.database != "echograph_test"
                or url.host not in {"localhost", "127.0.0.1", "::1"} or url.query):
            self.fail("Disposable local PostgreSQL echograph_test required")
        admin = create_engine(url, hide_parameters=True)
        self.addCleanup(admin.dispose)

        def scoped(role):
            engine = create_engine(url, hide_parameters=True)
            self.addCleanup(engine.dispose)

            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            return engine

        api = scoped("echograph_workspace_runtime")
        worker = scoped("echograph_analysis_worker_runtime")
        owner, outsider = uuid4(), uuid4()
        workspace = WorkspaceStore(api).create_workspace(owner, "Hosted worker fixture")["id"]

        def cleanup():
            with admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.pending_recording_deletions WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.analysis_results WHERE job_id IN (SELECT id FROM echograph.analysis_jobs WHERE workspace_id=:w)"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)

        jobs = JobStore(api)
        worker_jobs = WorkerJobStore(worker)
        worker_results = WorkerResultStore(worker)
        results = ResultStore(api)

        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            storage = PrivateStorage(root)
            transport = Mock()
            staging = HostedReadStaging(transport, storage)

            def register(raw):
                metadata = validate_upload_metadata(filename="fixture.wav", title="Fixture",
                                                    content_type="audio/wav", authorized=True)
                with storage.stage(BytesIO(raw)) as (directory, name):
                    validation = validate_audio_file(directory, name, metadata)
                key = uuid4()
                recording = RecordingStore(api).create_recording(
                    owner, workspace, metadata, validation, key)["id"]
                jobs.enqueue(owner, workspace, recording)
                return recording, key

            raw = silence()
            recording, key = register(raw)
            transport.read_verified.return_value = raw
            self.assertEqual(process_next_hosted(worker_jobs, worker_results, staging), Outcome.SUCCEEDED)
            self.assertEqual(jobs.get_status(owner, workspace, recording)["status"], "succeeded")
            result = results.get_result(owner, workspace, recording)
            self.assertIsNotNone(result)
            self.assertIsNone(results.get_result(outsider, workspace, recording))
            self.assertEqual(transport.read_verified.call_args.args, (key,))
            self.assertEqual(list(root.iterdir()), [])

            second_raw = silence(16000)
            second, second_key = register(second_raw)

            def erase(*_args, **_kwargs):
                self.assertTrue(DeletionStore(api).request(owner, workspace, second))
                return second_raw

            transport.read_verified.side_effect = erase
            with patch("echograph.analysis_worker.extract_audio_and_pitch") as decode:
                self.assertEqual(process_next_hosted(worker_jobs, worker_results, staging), Outcome.SUPERSEDED)
                decode.assert_not_called()
            self.assertEqual(transport.read_verified.call_args.args, (second_key,))
            self.assertIsNone(jobs.get_status(owner, workspace, second))
            self.assertIsNone(results.get_result(owner, workspace, second))
            self.assertEqual(list(root.iterdir()), [])
            self.assertEqual(process_next_hosted(worker_jobs, worker_results, staging), Outcome.IDLE)


if __name__ == "__main__":
    unittest.main()
