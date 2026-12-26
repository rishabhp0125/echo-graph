"""Recording DB tests use synthetic metadata only and disposable PostgreSQL.

No fixtures contain audio or claimed rights-cleared material. Technical fields
are synthetic values for database behavior tests, not decoder results.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
import os
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.media_validation import AudioValidation, UploadMetadata, MAX_FILE_BYTES
from echograph.recording_contract import (
    DuplicateRecording, RecordingAccessDenied, RecordingQuotaExceeded,
    MAX_WORKSPACE_RECORDINGS, MAX_WORKSPACE_RECORDING_BYTES,
)
from echograph.recording_store import RecordingStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_METADATA = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)


def validation(label: str, size: int = 44) -> AudioValidation:
    return AudioValidation(size, sha256(label.encode()).hexdigest(), 1.0, 8000, 1, "pcm_s16le", "wav")


@unittest.skipUnless(_TEST_URL, "TEST_DATABASE_URL is unset; PostgreSQL tests not run")
class RecordingStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = make_url(_TEST_URL)
        if cls.url.get_backend_name() != "postgresql" or cls.url.database != "echograph_test":
            raise ValueError("integration tests require disposable PostgreSQL echograph_test")
        cls.engine = create_engine(cls.url, hide_parameters=True)
        cls.addClassCleanup(cls.engine.dispose)
        cls.store = RecordingStore(cls.engine)
        cls.workspaces = WorkspaceStore(cls.engine)

    def workspace(self):
        owner = uuid4()
        workspace = self.workspaces.create_workspace(owner, "Recording integration test")["id"]

        def cleanup():
            with self.engine.begin() as conn:
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:id"), {"id": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:id"), {"id": workspace})

        self.addCleanup(cleanup)
        return owner, workspace

    def add(self, principal, workspace, label, *, size=44, key=None):
        return self.store.create_recording(principal, workspace, _METADATA,
                                           validation(label, size), key or uuid4())

    def member(self, workspace, role):
        principal = uuid4()
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id, user_id, role) VALUES (:workspace, :principal, :role)
            """), {"workspace": workspace, "principal": principal, "role": role})
        return principal

    def test_workspace_isolation_duplicate_scope_and_safe_metadata(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        object_key = uuid4()
        row = self.add(owner, workspace, "same fixture bytes", key=object_key)
        self.assertEqual(row["workspace_id"], workspace)
        self.assertEqual(row["title"], "Fixture")
        self.assertEqual(row["size_bytes"], 44)
        self.assertTrue({"object_key", "sha256_hex", "uploader_id", "rights_attested"}.isdisjoint(row))
        with self.assertRaises(DuplicateRecording):
            self.add(owner, workspace, "same fixture bytes")
        other_row = self.add(other, other_workspace, "same fixture bytes")
        self.assertNotEqual(row["id"], other_row["id"])
        self.assertEqual(self.store.list_recordings(owner, workspace), [row])
        self.assertIsNone(self.store.list_recordings(other, workspace))
        self.assertIsNone(self.store.list_recordings(owner, uuid4()))
        self.assertFalse(self.store.can_upload(other, workspace))
        with self.assertRaises(RecordingAccessDenied):
            self.add(other, workspace, "same fixture bytes")
        with self.engine.connect() as conn:
            saved = conn.execute(text("""SELECT object_key, uploader_id, rights_attested
                FROM echograph.recordings WHERE id=:id
            """), {"id": row["id"]}).one()
        self.assertEqual(tuple(saved), (object_key, owner, True))

    def test_roles_revocation_and_empty_page(self):
        owner, workspace = self.workspace()
        viewer = self.member(workspace, "viewer")
        contributor = self.member(workspace, "contributor")
        editor = self.member(workspace, "editor")
        self.assertEqual(self.store.list_recordings(viewer, workspace), [])
        self.assertFalse(self.store.can_upload(viewer, workspace))
        with self.assertRaises(RecordingAccessDenied):
            self.add(viewer, workspace, "viewer")
        for principal in (owner, contributor, editor):
            self.assertTrue(self.store.can_upload(principal, workspace))
            self.add(principal, workspace, str(principal))
        self.assertEqual(len(self.store.list_recordings(viewer, workspace)), 3)
        with self.engine.begin() as conn:
            conn.execute(text("""UPDATE echograph.workspace_memberships SET active=false
                WHERE workspace_id=:workspace AND user_id=:principal
            """), {"workspace": workspace, "principal": contributor})
        self.assertIsNone(self.store.list_recordings(contributor, workspace))
        self.assertFalse(self.store.can_upload(contributor, workspace))
        with self.assertRaises(RecordingAccessDenied):
            self.add(contributor, workspace, "after revocation")

    def test_concurrent_workspace_count_quota(self):
        owner, workspace = self.workspace()
        # Leave one room, then race two requests for it.
        for i in range(MAX_WORKSPACE_RECORDINGS - 1):
            self.add(owner, workspace, f"existing-{i}")
        barrier = Barrier(2, timeout=15)

        def create(i):
            barrier.wait()
            try:
                return self.add(owner, workspace, f"race-{i}")
            except RecordingQuotaExceeded:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            rows = list(executor.map(create, range(2), timeout=30))
        self.assertEqual(sum(row is not None for row in rows), 1)
        self.assertEqual(len(self.store.list_recordings(owner, workspace)), MAX_WORKSPACE_RECORDINGS)
        with self.assertRaises(RecordingQuotaExceeded):
            self.add(owner, workspace, "overflow")

    def test_workspace_byte_quota(self):
        owner, workspace = self.workspace()
        count = MAX_WORKSPACE_RECORDING_BYTES // MAX_FILE_BYTES
        for i in range(count):
            self.add(owner, workspace, f"large-{i}", size=MAX_FILE_BYTES)
        with self.assertRaises(RecordingQuotaExceeded):
            self.add(owner, workspace, "byte overflow", size=1)

    def test_cross_workspace_global_count_and_byte_caps(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        with self.engine.connect() as conn:
            count, total = conn.execute(text(
                "SELECT count(*), coalesce(sum(size_bytes), 0) FROM echograph.recordings"
            )).one()

        # Smaller caps exercise the same SQL and lock protocol with bounded
        # test data, while real constants govern the deployed implementation.
        barrier = Barrier(2, timeout=15)

        def create(pair):
            principal, space = pair
            barrier.wait()
            try:
                return self.add(principal, space, "global race", size=44)
            except RecordingQuotaExceeded:
                return None

        with patch("echograph.recording_store.MAX_GLOBAL_RECORDINGS", count + 1):
            with ThreadPoolExecutor(max_workers=2) as executor:
                rows = list(executor.map(create, [(owner, workspace), (other, other_workspace)], timeout=30))
        self.assertEqual(sum(row is not None for row in rows), 1)
        with patch("echograph.recording_store.MAX_GLOBAL_RECORDING_BYTES", total + 44):
            with self.assertRaises(RecordingQuotaExceeded):
                self.add(owner, workspace, "global bytes", size=1)

    def test_concurrent_duplicate_has_one_winner(self):
        owner, workspace = self.workspace()
        barrier = Barrier(2, timeout=15)

        def create(_):
            barrier.wait()
            try:
                return self.add(owner, workspace, "same bytes")
            except DuplicateRecording:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            rows = list(executor.map(create, range(2), timeout=30))
        self.assertEqual(sum(row is not None for row in rows), 1)
        self.assertEqual(len(self.store.list_recordings(owner, workspace)), 1)

    def test_pagination_and_invalid_input(self):
        owner, workspace = self.workspace()
        rows = [self.add(owner, workspace, str(i)) for i in range(3)]
        self.assertEqual(self.store.list_recordings(owner, workspace, limit=2), rows[:2])
        self.assertEqual(self.store.list_recordings(owner, workspace, limit=2, offset=2), rows[2:])
        self.assertEqual(self.store.list_recordings(owner, workspace, offset=3), [])
        for kwargs in ({"limit": 0}, {"limit": 51}, {"limit": True}, {"offset": -1}, {"offset": 10001}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.store.list_recordings(owner, workspace, **kwargs)
        for invalid in (
            replace(validation("bad"), size_bytes=0),
            replace(validation("bad"), sha256_hex="not hash"),
            replace(validation("bad"), duration_seconds=float("nan")),
            replace(validation("bad"), channels=True),
            replace(validation("bad"), codec="mp3"),
        ):
            with self.assertRaises(ValueError):
                self.store.create_recording(owner, workspace, _METADATA, invalid, uuid4())
        with self.assertRaises(ValueError):
            self.store.create_recording(owner, workspace, replace(_METADATA, authorized=False),
                                        validation("denied rights"), uuid4())

    def test_object_key_unique_and_runtime_role(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        runtime_engine = create_engine(self.url, hide_parameters=True)
        self.addCleanup(runtime_engine.dispose)

        @event.listens_for(runtime_engine, "connect")
        def set_runtime_role(connection, _):
            with connection.cursor() as cursor:
                cursor.execute("SET ROLE echograph_workspace_runtime")
            connection.commit()

        store = RecordingStore(runtime_engine)
        key = uuid4()
        row = store.create_recording(owner, workspace, _METADATA, validation("stored"), key)
        self.assertEqual(store.list_recordings(owner, workspace), [row])
        self.assertIsNone(store.list_recordings(other, workspace))
        with self.assertRaises(IntegrityError):
            store.create_recording(other, other_workspace, _METADATA, validation("another"), key)
        self.assertEqual(store.list_recordings(other, other_workspace), [])
        for statement in (
            "SELECT object_key FROM echograph.recordings",
            "SELECT uploader_id FROM echograph.recordings",
            "UPDATE echograph.recordings SET title='forbidden'",
            "DELETE FROM echograph.recordings",
        ):
            with self.subTest(statement=statement):
                with self.assertRaises(DBAPIError) as error, runtime_engine.begin() as conn:
                    conn.execute(text(statement))
                self.assertEqual(error.exception.orig.sqlstate, "42501")


if __name__ == "__main__":
    unittest.main()
