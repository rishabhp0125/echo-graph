"""A separately restricted one-shot local original erasure runner."""
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import wave

from fastapi.testclient import TestClient
from sqlalchemy import text

from echograph import main, local_deletion_worker as worker
from echograph.api import create_app
from echograph.deletion_store import DeletionStore
from echograph.private_storage import PrivateStorage
from echograph.recording_store import RecordingStore
from echograph.workspace_store import WorkspaceStore


URL = "postgresql+psycopg://test:placeholder@127.0.0.1/echograph_test"
ENV = {"ECHO_LOCAL_ANALYSIS": "1", "ECHO_DELETION_WORKER_DATABASE_URL": URL}


class WorkerTests(unittest.TestCase):
    def test_one_shot_explicit_and_fail_closed(self):
        with patch.object(worker, "_engine") as engine, patch.object(worker, "local_storage") as storage, \
                patch.object(worker, "verify_local_role") as verify, patch.object(worker, "DeletionWorkerStore") as store:
            self.assertIs(worker.run_one({}), worker.Outcome.UNAVAILABLE)
            self.assertIs(worker.run_one({**ENV, "ECHO_DELETION_WORKER_DATABASE_URL":
                                         URL.replace("127.0.0.1", "192.0.2.1")}), worker.Outcome.UNAVAILABLE)
            engine.assert_not_called()
            process = store.return_value.process_next
            process.return_value = True
            self.assertIs(worker.run_one(ENV), worker.Outcome.ERASED_ORIGINAL)
            verify.assert_called_once_with(engine.return_value, main.DELETION_ROLE)
            process.assert_called_once_with(storage.return_value)
            engine.return_value.dispose.assert_called_once()
            process.return_value = False
            self.assertIs(worker.run_one(ENV), worker.Outcome.IDLE)
            process.side_effect = OSError("sensitive")
            self.assertIs(worker.run_one(ENV), worker.Outcome.UNAVAILABLE)
            self.assertEqual(process.call_count, 3)
            verify.side_effect = ValueError("wrong role")
            self.assertIs(worker.run_one(ENV), worker.Outcome.UNAVAILABLE)
            self.assertEqual(process.call_count, 3)

    def test_only_outcome_no_cli_arguments(self):
        with patch.object(worker, "run_one", return_value=worker.Outcome.ERASED_ORIGINAL) as run, \
                patch("sys.argv", ["local_deletion_worker"]), patch("builtins.print") as output:
            self.assertEqual(worker.main(), 0)
            output.assert_called_once_with("erased_original")
            run.assert_called_once()
        with patch.object(worker, "run_one") as run, \
                patch("sys.argv", ["local_deletion_worker", "unexpected"]), patch("builtins.print") as output:
            self.assertEqual(worker.main(), 1)
            output.assert_called_once_with("unavailable")
            run.assert_not_called()

    def test_local_opt_in_only_wiring(self):
        env = {"DATABASE_URL": URL, "SUPABASE_URL": "https://auth.invalid",
               "SUPABASE_ANON_KEY": "test-placeholder"}
        with patch.dict(os.environ, env, clear=True), patch.object(main, "_engine"), \
                patch.object(main, "local_storage"), patch.object(main, "verify_local_role"), \
                patch.object(main, "create_app") as create:
            main.create_app_from_env()
            self.assertNotIn("deletion_store", create.call_args.kwargs)
        with patch.dict(os.environ, {**env, "ECHO_LOCAL_ANALYSIS": "1"}, clear=True), \
                patch.object(main, "_engine"), patch.object(main, "local_storage"), \
                patch.object(main, "verify_local_role"), patch.object(main, "create_app") as create:
            # This wiring test avoids replacing the actual loopback middleware.
            create.return_value.middleware = Mock(return_value=lambda f: f)
            main.create_app_from_env()
            self.assertIsInstance(create.call_args.kwargs["deletion_store"], DeletionStore)


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class LocalDeletionIntegrationTests(unittest.TestCase):
    def test_real_request_then_separate_login_erases_local_original(self):
        url = main.database_url(os.environ["TEST_DATABASE_URL"])
        self.assertIn(url.host, {"localhost", "127.0.0.1", "::1"})
        self.assertEqual(url.database, "echograph_test")
        self.assertFalse(url.query)
        if url.host == "localhost":
            url = url.set(host="127.0.0.1")
        admin = main._engine(url, local_analysis=True)
        self.addCleanup(admin.dispose)
        api_login = "eg_del_api_" + uuid4().hex
        worker_login = "eg_del_worker_" + uuid4().hex
        api_password, worker_password = uuid4().hex, uuid4().hex
        workspace = None
        api = None
        try:
            with admin.begin() as conn:
                for login, password, role in (
                    (api_login, api_password, main.API_ROLE),
                    (worker_login, worker_password, main.DELETION_ROLE),
                ):
                    conn.execute(text(f"CREATE ROLE {login} LOGIN INHERIT PASSWORD '{password}'"))
                    conn.execute(text(f"GRANT {role} TO {login}"))
            api = main._engine(url.set(username=api_login, password=api_password), local_analysis=True)
            main.verify_local_role(api, main.API_ROLE)
            with self.assertRaises(ValueError):
                main.verify_local_role(api, main.DELETION_ROLE)
            owner, other = uuid4(), uuid4()
            workspaces = WorkspaceStore(api)
            workspace = workspaces.create_workspace(owner, "Deletion test")["id"]
            path = f"/api/workspaces/{workspace}/recordings"
            with TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                storage = PrivateStorage(root)
                out = BytesIO()
                with wave.open(out, "wb") as sink:
                    sink.setnchannels(1)
                    sink.setsampwidth(2)
                    sink.setframerate(16000)
                    sink.writeframes(bytes(1600))  # nonmusical silence
                headers = {"Authorization": "Bearer owner", "Content-Type": "audio/wav",
                           "X-Recording-Filename": "fixture.wav", "X-Recording-Title": "Fixture",
                           "X-Recording-Authorized": "true"}
                app = create_app(workspaces, {"owner": owner, "other": other}.get,
                                 recording_store=RecordingStore(api), recording_storage=storage,
                                 deletion_store=DeletionStore(api))
                with TestClient(app) as client:
                    upload = client.post(path, headers=headers, content=out.getvalue())
                    self.assertEqual(upload.status_code, 201, upload.text)
                    target = path + "/" + upload.json()["id"]
                    denied = client.delete(target, headers={"Authorization": "Bearer other"})
                    self.assertEqual(denied.status_code, 404)
                    accepted = client.delete(target, headers=headers)
                    self.assertEqual(accepted.status_code, 202, accepted.text)
                    self.assertEqual(client.get(path, headers=headers).json(), [])
                    self.assertEqual(client.delete(target, headers=headers).status_code, 404)
                    self.assertEqual(len([p for p in root.rglob("*") if p.is_file()]), 1)
                worker_url = url.set(username=worker_login, password=worker_password)
                env = {**ENV, "ECHO_LOCAL_STORAGE_ROOT": str(root),
                       "ECHO_DELETION_WORKER_DATABASE_URL": worker_url.render_as_string(hide_password=False)}
                # The wrong login must not touch any queued bytes.
                wrong = url.set(username=api_login, password=api_password)
                self.assertIs(worker.run_one({**env, "ECHO_DELETION_WORKER_DATABASE_URL":
                    wrong.render_as_string(hide_password=False)}), worker.Outcome.UNAVAILABLE)
                self.assertEqual(len([p for p in root.rglob("*") if p.is_file()]), 1)
                self.assertIs(worker.run_one(env), worker.Outcome.ERASED_ORIGINAL)
                self.assertFalse(any(p.is_file() for p in root.rglob("*")))
                self.assertIs(worker.run_one(env), worker.Outcome.IDLE)
                with admin.connect() as conn:
                    pending = conn.execute(text("SELECT count(*) FROM echograph.pending_recording_deletions "
                                                "WHERE workspace_id=:w"), {"w": workspace}).scalar_one()
                    self.assertEqual(pending, 0)
        finally:
            if api is not None:
                api.dispose()
            with admin.begin() as conn:
                if workspace is not None:
                    conn.execute(text("DELETE FROM echograph.pending_recording_deletions WHERE workspace_id=:w"),
                                 {"w": workspace})
                    conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                    conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
                for login in (api_login, worker_login):
                    conn.execute(text(f"DROP ROLE IF EXISTS {login}"))
