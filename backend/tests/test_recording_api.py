"""Local HTTP + real decoder and storage tests; no live provider."""
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID, uuid4
import wave

from fastapi.testclient import TestClient

from echograph.api import create_app
from echograph.recording_contract import DuplicateRecording, RecordingAccessDenied, RecordingQuotaExceeded
from echograph.private_storage import PrivateStorage

A, B, W = UUID(int=1), UUID(int=2), UUID(int=3)
HEADERS = {"Authorization": "Bearer alice", "Content-Type": "audio/wav",
           "X-Recording-Filename": "fixture.wav", "X-Recording-Title": "Practice",
           "X-Recording-Authorized": "true"}
PATH = f"/api/workspaces/{W}/recordings"


def silence():
    out = BytesIO()
    with wave.open(out, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(16000)
        sink.writeframes(bytes(1600))
    return out.getvalue()


class FakeStore:
    def __init__(self):
        self.rows = []
        self.keys = []
        self.rejection = None
    def can_upload(self, principal, workspace):
        return principal == A and workspace == W
    def list_recordings(self, principal, workspace, *, limit, offset):
        if principal != A or workspace != W:
            return None
        return self.rows[offset:offset+limit]
    def create_recording(self, principal, workspace, metadata, validation, key):
        if self.rejection:
            raise self.rejection()
        self.keys.append(key)
        row = {"id": uuid4(), "workspace_id": workspace, "filename": metadata.filename,
               "title": metadata.title, "content_type": metadata.content_type,
               "size_bytes": validation.size_bytes, "duration_seconds": validation.duration_seconds,
               "sample_rate": validation.sample_rate, "channels": validation.channels,
               "codec": validation.codec, "format": validation.format,
               "created_at": datetime.now(timezone.utc)}
        self.rows.append(row)
        return row


class RecordingApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = FakeStore()
        self.client = TestClient(create_app(None, {"alice": A, "bob": B}.get,
                                            recording_store=self.store,
                                            recording_storage=PrivateStorage(self.root)))
        self.addCleanup(self.client.close)

    def test_upload_list_isolation_and_no_key_disclosure(self):
        response = self.client.post(PATH, headers=HEADERS, content=silence())
        self.assertEqual(response.status_code, 201, response.text)
        row = response.json()
        self.assertEqual(row["title"], "Practice")
        self.assertEqual(row["size_bytes"], len(silence()))
        self.assertNotIn("object_key", row)
        self.assertNotIn("sha256_hex", row)
        self.assertEqual(self.client.get(PATH, headers=HEADERS).json(), [row])
        bob = {**HEADERS, "Authorization": "Bearer bob"}
        self.assertEqual(self.client.get(PATH, headers=bob).status_code, 404)
        self.assertEqual(self.client.post(PATH, headers=bob, content=silence()).status_code, 404)
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.assertEqual(len(self.store.rows), 1)

    def test_reject_malformed_denied_or_oversize(self):
        for headers, content, status in [
            ({**HEADERS, "X-Recording-Authorized": "false"}, silence(), 422),
            ({**HEADERS, "X-Recording-Filename": "..%2Fbad.wav"}, silence(), 422),
            (HEADERS, b"not audio", 422),
            ({**HEADERS, "Content-Length": str(21*1024*1024)}, b"x", 413),
            ({**HEADERS, "Content-Encoding": "gzip"}, b"x", 415),
        ]:
            with self.subTest(status=status):
                self.assertEqual(self.client.post(PATH, headers=headers, content=content).status_code, status)
        self.assertEqual(self.store.rows, [])

    def test_definite_store_rejections_cleanup(self):
        for error, status in [(DuplicateRecording, 409), (RecordingQuotaExceeded, 409), (RecordingAccessDenied, 404)]:
            self.store.rejection = error
            response = self.client.post(PATH, headers=HEADERS, content=silence())
            self.assertEqual(response.status_code, status, response.text)
            # No new persistent file or temporary staging bytes.
            self.assertFalse(any(p.is_file() for p in self.root.rglob("*")))
        self.assertEqual(self.store.rows, [])

    def test_ambiguous_store_failure_keeps_private_bytes(self):
        self.store.rejection = RuntimeError
        result = self.client.post(PATH, headers=HEADERS, content=silence())
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json(), {"detail": "Recording service unavailable"})
        files = [p for p in self.root.rglob("*") if p.is_file()]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), silence())

    def test_duplicate_header_rejected(self):
        headers = list(HEADERS.items()) + [("Content-Type", "audio/wav")]
        self.assertEqual(self.client.post(PATH, headers=headers, content=silence()).status_code, 400)

    def test_chunked_bound_and_pagination(self):
        from unittest.mock import patch
        with patch("echograph.recording_api.MAX_FILE_BYTES", 6):
            response = self.client.post(PATH, headers=HEADERS, content=iter([b"1234", b"5678"]))
            self.assertEqual(response.status_code, 413)
        self.assertEqual(self.client.get(PATH+"?limit=51", headers=HEADERS).status_code, 422)

    def test_disabled_recording_route(self):
        with TestClient(create_app(None, {"alice": A}.get)) as client:
            self.assertEqual(client.get(PATH, headers=HEADERS).status_code, 404)


class RecordingApiDatabaseTests(unittest.TestCase):
    def test_real_recording_database_and_local_bytes(self):
        import os
        db_url = os.environ.get("TEST_DATABASE_URL")
        if not db_url:
            self.skipTest("Disposable PostgreSQL unavailable")
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from echograph.recording_store import RecordingStore
        from echograph.workspace_store import WorkspaceStore
        url = make_url(db_url)
        self.assertEqual(url.get_backend_name(), "postgresql")
        self.assertEqual(url.database, "echograph_test")
        admin = create_engine(url, hide_parameters=True)
        self.addCleanup(admin.dispose)
        runtime = create_engine(url, hide_parameters=True)
        self.addCleanup(runtime.dispose)
        @event.listens_for(runtime, "connect")
        def role(connection, _):
            with connection.cursor() as cursor:
                cursor.execute("SET ROLE echograph_workspace_runtime")
            connection.commit()
        alice, bob = uuid4(), uuid4()
        workspaces = WorkspaceStore(runtime)
        workspace = workspaces.create_workspace(alice, "Private test")["id"]
        def cleanup():
            with admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"), {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"), {"w": workspace})
        self.addCleanup(cleanup)
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            path = f"/api/workspaces/{workspace}/recordings"
            with TestClient(create_app(workspaces, {"alice": alice, "bob": bob}.get,
                                       recording_store=RecordingStore(runtime),
                                       recording_storage=PrivateStorage(root))) as client:
                first = client.post(path, headers=HEADERS, content=silence())
                self.assertEqual(first.status_code, 201, first.text)
                self.assertEqual(client.get(path, headers=HEADERS).json(), [first.json()])
                self.assertEqual(client.post(path, headers=HEADERS, content=silence()).status_code, 409)
                self.assertEqual(client.get(path, headers={"Authorization": "Bearer bob"}).status_code, 404)
                files = [p for p in root.rglob("*") if p.is_file()]
                self.assertEqual(len(files), 1)
                self.assertEqual(files[0].read_bytes(), silence())
                with admin.begin() as conn:
                    conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w"), {"w": workspace})
                self.assertEqual(client.get(path, headers=HEADERS).status_code, 404)
                self.assertEqual(client.post(path, headers=HEADERS, content=silence()).status_code, 404)
