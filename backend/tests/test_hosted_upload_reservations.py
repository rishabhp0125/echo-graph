"""Durable hosted pre-upload allocation and fencing on disposable PostgreSQL.

Metadata/digests are synthetic; no audio, network storage or provider access.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from threading import Barrier
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.deletion_store import DeletionStore
from echograph.hosted_upload_reservations import HostedUploadReservations
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.recording_contract import (
    DuplicateRecording, RecordingAccessDenied, RecordingQuotaExceeded,
)
from echograph.recording_store import RecordingStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_MIB = 1024 * 1024
_RESERVE = text("""SELECT echograph.reserve_hosted_upload(
    :p, :w, :k, :t, :size, CAST(:digest AS varchar))""")
_BEGIN = text("SELECT echograph.begin_hosted_upload(:p,:w,:k,:t)")
_CANCEL = text("SELECT echograph.cancel_unstarted_hosted_upload(:p,:w,:k,:t)")


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class HostedUploadReservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("disposable PostgreSQL echograph_test required")
        cls.admin = create_engine(url, hide_parameters=True)
        cls.addClassCleanup(cls.admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)

            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()

            cls.addClassCleanup(engine.dispose)
            return engine

        cls.api = role_engine("echograph_workspace_runtime")
        cls.analysis = role_engine("echograph_analysis_worker_runtime")
        cls.eraser = role_engine("echograph_deletion_worker_runtime")
        cls.recordings = RecordingStore(cls.api)
        cls.deletion = DeletionStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(
            owner, "Reservation integration"
        )["id"]

        def cleanup():
            with self.admin.begin() as conn:
                for table in ("hosted_upload_reservations", "pending_recording_deletions",
                              "recordings", "workspaces"):
                    column = "id" if table == "workspaces" else "workspace_id"
                    conn.execute(text(f"DELETE FROM echograph.{table} WHERE {column}=:w"),
                                 {"w": workspace})
        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role, active=True):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id,user_id,role,active) VALUES (:w,:p,:role,:active)"""),
                {"w": workspace, "p": principal, "role": role, "active": active})
        return principal

    def args(self, owner, workspace, **overrides):
        return dict(p=owner, w=workspace, k=uuid4(), t=uuid4(),
                    size=44, digest=sha256(uuid4().bytes).hexdigest()) | overrides

    def call(self, statement, params, engine=None):
        with (engine or self.api).begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return conn.execute(statement, params).scalar_one()

    def counts(self, workspace):
        with self.api.connect() as conn:
            return conn.execute(text("""SELECT count(*), coalesce(sum(size_bytes),0)
                FROM echograph.recording_allocations WHERE workspace_id=:w"""),
                {"w": workspace}).one()

    def add_recording(self, params):
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        validation = AudioValidation(params["size"], params["digest"], 1.0,
                                     8000, 1, "pcm_s16le", "wav")
        return self.recordings.create_recording(params["p"], params["w"], metadata,
                                                validation, params["k"])

    def test_authorization_and_invalid_metadata(self):
        owner, workspace = self.workspace()
        other, _ = self.workspace()
        forbidden = [other, self.member(workspace, "viewer"),
                     self.member(workspace, "editor", active=False)]
        args = self.args(owner, workspace)
        self.assertEqual(self.call(_RESERVE, args), "reserved")
        for principal in forbidden:
            # An unauthorized caller must not learn that the key/digest exists.
            self.assertEqual(self.call(_RESERVE, args | {"p": principal}), "denied")
            self.assertFalse(self.call(_BEGIN, args | {"p": principal}))
            self.assertFalse(self.call(_CANCEL, args | {"p": principal}))
        for value in (0, -1, 20 * _MIB + 1, None):
            self.assertEqual(self.call(_RESERVE,
                                       self.args(owner, workspace, size=value)), "invalid")
        for digest in ("", "A" * 64, "0" * 63, "x" * 64, None):
            self.assertEqual(self.call(_RESERVE,
                                       self.args(owner, workspace, digest=digest)), "invalid")
        self.assertEqual(self.counts(workspace), (1, 44))
        for role in ("editor", "contributor"):
            member = self.member(workspace, role)
            valid = self.args(member, workspace)
            self.assertEqual(self.call(_RESERVE, valid), "reserved")
            self.assertTrue(self.call(_CANCEL, valid))

    def test_key_and_digest_conflicts_across_allocation_types(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        reservation = self.args(owner, workspace)
        self.assertEqual(self.call(_RESERVE, reservation), "reserved")
        self.assertEqual(self.call(_RESERVE,
                                   self.args(owner, workspace, digest=reservation["digest"])),
                         "duplicate")
        self.assertEqual(self.call(_RESERVE,
                                   self.args(other, other_workspace, k=reservation["k"])),
                         "conflict")
        with self.assertRaises(DuplicateRecording):
            self.add_recording(self.args(owner, workspace, digest=reservation["digest"]))
        with self.assertRaises(IntegrityError):
            self.add_recording(self.args(other, other_workspace, k=reservation["k"]))

        # A live object and its pending-deletion key both exclude reservations.
        local = self.args(owner, workspace)
        recording = self.add_recording(local)
        self.assertEqual(self.call(_RESERVE,
                                   self.args(owner, workspace, digest=local["digest"])),
                         "duplicate")
        target = self.args(other, other_workspace, k=local["k"])
        self.assertEqual(self.call(_RESERVE, target), "conflict")
        self.assertTrue(self.deletion.request(owner, workspace, recording["id"]))
        self.assertEqual(self.call(_RESERVE, target), "conflict")
        # Same bytes across a different authorized workspace are not duplicates.
        self.assertEqual(self.call(_RESERVE,
                                   self.args(other, other_workspace,
                                             digest=reservation["digest"])), "reserved")

    def test_begin_cancel_fence_revocation_and_rollback(self):
        owner, workspace = self.workspace()
        member = self.member(workspace, "contributor")
        args = self.args(member, workspace)
        self.assertEqual(self.call(_RESERVE, args), "reserved")
        for wrong in ({"p": owner}, {"t": uuid4()}, {"k": uuid4()}):
            self.assertFalse(self.call(_BEGIN, args | wrong))
            self.assertFalse(self.call(_CANCEL, args | wrong))
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        # Beginning is durable only when its transaction commits.
        with self.api.begin() as conn:
            self.assertTrue(conn.execute(_BEGIN, args).scalar_one())
            conn.rollback()
        self.assertTrue(self.call(_BEGIN, args))
        self.assertFalse(self.call(_BEGIN, args))
        self.assertFalse(self.call(_CANCEL, args))

        other = self.args(member, workspace)
        self.assertEqual(self.call(_RESERVE, other), "reserved")
        with self.api.begin() as conn:
            self.assertTrue(conn.execute(text("SELECT echograph.workspace_revoke_member(:o,:w,:p)"),
                                         {"o": owner, "w": workspace, "p": member}).scalar_one())
        self.assertFalse(self.call(_BEGIN, other))
        self.assertFalse(self.call(_CANCEL, other))
        self.assertEqual(self.counts(workspace), (2, 88))

        owner_args = self.args(owner, workspace)
        self.assertEqual(self.call(_RESERVE, owner_args), "reserved")
        self.assertTrue(self.call(_CANCEL, owner_args))
        self.assertFalse(self.call(_BEGIN, owner_args))
        self.assertFalse(self.call(_CANCEL, owner_args))
        self.assertEqual(self.counts(workspace), (2, 88))

    def test_concurrent_begin_cancel_has_single_winner(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.assertEqual(self.call(_RESERVE, args), "reserved")
        barrier = Barrier(2, timeout=10)

        def compete(statement):
            barrier.wait()
            return self.call(statement, args)

        with ThreadPoolExecutor(max_workers=2) as executor:
            began, cancelled = list(executor.map(compete, (_BEGIN, _CANCEL), timeout=20))
        self.assertEqual(sorted((began, cancelled)), [False, True])
        self.assertEqual(self.counts(workspace), (1, 44) if began else (0, 0))
        self.assertFalse(self.call(_BEGIN, args))
        self.assertFalse(self.call(_CANCEL, args))

    def test_workspace_quota_counts_reservation_and_pending_deletion(self):
        owner, workspace = self.workspace()
        local = self.args(owner, workspace, size=20 * _MIB)
        recording = self.add_recording(local)
        self.assertTrue(self.deletion.request(owner, workspace, recording["id"]))
        reservations = [self.args(owner, workspace, size=20 * _MIB) for _ in range(4)]
        for args in reservations:
            self.assertEqual(self.call(_RESERVE, args), "reserved")
        self.assertEqual(self.counts(workspace), (5, 100 * _MIB))
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace)), "quota")
        with self.assertRaises(RecordingQuotaExceeded):
            self.add_recording(self.args(owner, workspace))
        self.assertTrue(self.call(_CANCEL, reservations[0]))
        self.assertEqual(self.counts(workspace), (4, 80 * _MIB))
        self.assertEqual(self.call(_RESERVE,
                                   self.args(owner, workspace, size=20 * _MIB)), "reserved")

    def test_concurrent_reservations_at_workspace_count_cap(self):
        owner, workspace = self.workspace()
        for _ in range(9):
            self.assertEqual(self.call(_RESERVE, self.args(owner, workspace)), "reserved")
        barrier = Barrier(2, timeout=10)

        def reserve(_):
            args = self.args(owner, workspace)
            barrier.wait()
            return self.call(_RESERVE, args)

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(reserve, range(2), timeout=20))
        self.assertEqual(sorted(outcomes), ["quota", "reserved"])
        self.assertEqual(self.counts(workspace), (10, 440))
        with self.assertRaises(RecordingQuotaExceeded):
            self.add_recording(self.args(owner, workspace))

    def test_global_byte_quota_counts_across_workspaces(self):
        for _ in range(5):
            owner, workspace = self.workspace()
            for _ in range(5):
                self.assertEqual(self.call(_RESERVE,
                                           self.args(owner, workspace, size=20 * _MIB)), "reserved")
        owner, workspace = self.workspace()
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace)), "quota")
        self.assertEqual(self.counts(workspace), (0, 0))
        with self.assertRaises(RecordingQuotaExceeded):
            self.add_recording(self.args(owner, workspace))

    def test_internal_wrapper_uses_committed_ticket_and_maps_errors(self):
        owner, workspace = self.workspace()
        store = HostedUploadReservations(self.api)
        validated = AudioValidation(44, sha256(uuid4().bytes).hexdigest(), 1.0,
                                    8000, 1, "pcm_s16le", "wav")
        with self.assertRaises(RecordingAccessDenied):
            store.reserve(uuid4(), workspace, validated)
        ticket = store.reserve(owner, workspace, validated)
        self.assertEqual(ticket.principal_id, owner)
        self.assertEqual(ticket.workspace_id, workspace)
        self.assertNotEqual(ticket.object_key, ticket.attempt_token)
        self.assertEqual(self.counts(workspace), (1, 44))
        with self.assertRaises(DuplicateRecording):
            store.reserve(owner, workspace, validated)
        self.assertTrue(store.begin(ticket))
        self.assertFalse(store.begin(ticket))
        self.assertFalse(store.cancel_unstarted(ticket))
        self.assertEqual(self.counts(workspace), (1, 44))

    def test_scoped_grants_and_non_read_committed_denial(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        for engine in (self.api, self.analysis, self.eraser):
            with self.assertRaises(DBAPIError) as error, engine.begin() as conn:
                conn.execute(text("SELECT * FROM echograph.hosted_upload_reservations"))
            self.assertEqual(error.exception.orig.sqlstate, "42501")
        for engine in (self.analysis, self.eraser):
            for statement in (_RESERVE, _BEGIN, _CANCEL):
                with self.assertRaises(DBAPIError) as error:
                    self.call(statement, args, engine)
                self.assertEqual(error.exception.orig.sqlstate, "42501")
        # Repeatable-read snapshots cannot safely serialize quota reservations.
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertIn(conn.execute(_RESERVE, args).scalar_one(),
                              ("denied", "invalid"))
        self.assertEqual(self.counts(workspace), (0, 0))


if __name__ == "__main__":
    unittest.main()
