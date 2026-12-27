"""Test private one-job processing with actual nonmusical FFmpeg fixture."""
import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from uuid import uuid4
import wave

from echograph.analysis_worker import Outcome, process_next
from echograph.job_contract import FailureCode
from echograph.media_validation import validate_audio_file, validate_upload_metadata
from echograph.private_storage import PrivateStorage


def silence():
    out = BytesIO()
    with wave.open(out, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(8000)
        sink.writeframes(bytes(16000))
    return out.getvalue()


class WorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.storage = PrivateStorage(self.root)
        meta = validate_upload_metadata(filename="fixture.wav", title="Fixture",
                                        content_type="audio/wav", authorized=True)
        self.raw = silence()
        key = uuid4()
        with self.storage.stage(BytesIO(self.raw)) as (directory, name):
            validation = validate_audio_file(directory, name, meta)
            self.storage.persist(directory, name, key, expected_size=validation.size_bytes,
                                 expected_sha256=validation.sha256_hex)
        self.source = SimpleNamespace(object_key=key, validation=validation)
        self.lease = object()
        self.jobs, self.results = Mock(), Mock()
        self.jobs.claim_next.return_value = self.lease
        self.jobs.fail.return_value = True
        self.results.get_input.return_value = self.source
        self.results.complete.return_value = True

    def test_real_decode_success_and_cleanup(self):
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.SUCCEEDED)
        lease, acoustic, pitch = self.results.complete.call_args.args
        self.assertIs(lease, self.lease)
        self.assertEqual(acoustic.sample_count, 8000)
        self.assertEqual(acoustic.overall.silence_fraction, 1.0)
        self.assertTrue(all(frame.pitch_hz is None for frame in pitch.frames))
        self.jobs.fail.assert_not_called()
        self.assertEqual(self.results.get_input.call_count, 2)
        files = list(self.root.iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(hashlib.sha256(files[0].read_bytes()).hexdigest(),
                         self.source.validation.sha256_hex)

    def test_revoked_before_decode(self):
        self.results.get_input.side_effect = [self.source, None]
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.FAILURE_RECORDED)
        self.results.complete.assert_not_called()
        self.jobs.fail.assert_called_once_with(self.lease, FailureCode.PROCESSING_FAILED, retryable=False)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    def test_revoked_before_read(self):
        self.results.get_input.return_value = None
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.FAILURE_RECORDED)
        self.results.complete.assert_not_called()

    def test_missing_object_retryable(self):
        self.storage.delete(self.source.object_key)
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.FAILURE_RECORDED)
        self.jobs.fail.assert_called_once_with(self.lease, FailureCode.PROCESSING_FAILED, retryable=True)
        self.results.complete.assert_not_called()

    def test_ambiguous_result_commit_not_retried(self):
        self.results.complete.side_effect = RuntimeError("private database details")
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.UNAVAILABLE)
        self.jobs.fail.assert_not_called()

    def test_superseded_and_idle(self):
        self.results.complete.return_value = False
        self.jobs.fail.return_value = False
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.SUPERSEDED)
        self.jobs.claim_next.return_value = None
        self.assertEqual(process_next(self.jobs, self.results, self.storage), Outcome.IDLE)


class WorkerDatabaseTests(unittest.TestCase):
    def test_authorized_upload_to_job_to_durable_result(self):
        import os
        url = os.environ.get("TEST_DATABASE_URL")
        if not url:
            self.skipTest("Disposable PostgreSQL unavailable")
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from fastapi.testclient import TestClient
        from echograph.api import create_app
        from echograph.job_store import JobStore, WorkerJobStore
        from echograph.result_store import ResultStore, WorkerResultStore
        from echograph.recording_store import RecordingStore
        from echograph.workspace_store import WorkspaceStore
        db = make_url(url)
        self.assertEqual(db.get_backend_name(), "postgresql")
        self.assertEqual(db.database, "echograph_test")
        admin = create_engine(db, hide_parameters=True)
        self.addCleanup(admin.dispose)

        def scoped(role):
            engine = create_engine(db, hide_parameters=True)
            self.addCleanup(engine.dispose)
            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            return engine

        runtime = scoped("echograph_workspace_runtime")
        worker = scoped("echograph_analysis_worker_runtime")
        member, outsider = uuid4(), uuid4()
        workspaces = WorkspaceStore(runtime)
        workspace = workspaces.create_workspace(member, "Local worker integration")["id"]

        def cleanup():
            with admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.analysis_results WHERE job_id IN (SELECT id FROM echograph.analysis_jobs WHERE workspace_id=:w)"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.analysis_jobs WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)
        jobs = JobStore(runtime)
        results = ResultStore(runtime)
        with TemporaryDirectory() as temp:
            storage = PrivateStorage(Path(temp).resolve())
            app = create_app(workspaces, {"member": member, "outsider": outsider}.get,
                             recording_store=RecordingStore(runtime), recording_storage=storage,
                             analysis_job_store=jobs)
            with TestClient(app) as client:
                auth = {"Authorization": "Bearer member"}
                upload = client.post(f"/api/workspaces/{workspace}/recordings",
                                     content=silence(), headers={**auth,
                                        "Content-Type": "audio/wav",
                                        "X-Recording-Filename": "fixture.wav",
                                        "X-Recording-Title": "Fixture",
                                        "X-Recording-Authorized": "true"})
                self.assertEqual(upload.status_code, 201, upload.text)
                from uuid import UUID
                recording = UUID(upload.json()["id"])
                endpoint = f"/api/workspaces/{workspace}/recordings/{recording}/analysis"
                self.assertEqual(client.post(endpoint, headers=auth).status_code, 202)
                self.assertEqual(process_next(WorkerJobStore(worker), WorkerResultStore(worker), storage),
                                 Outcome.SUCCEEDED)
                self.assertEqual(client.get(endpoint, headers=auth).json()["status"], "succeeded")
                self.assertIsNotNone(results.get_result(member, workspace, recording))
                self.assertIsNone(results.get_result(outsider, workspace, recording))
                self.assertEqual(process_next(WorkerJobStore(worker), WorkerResultStore(worker), storage), Outcome.IDLE)
                with admin.begin() as conn:
                    conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w"),
                                 {"w": workspace})
                self.assertIsNone(results.get_result(member, workspace, recording))
                self.assertEqual(client.get(endpoint, headers=auth).status_code, 404)
