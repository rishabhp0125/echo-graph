"""Conservative recovery of hosted upload reservations on disposable PostgreSQL.

All fixtures are synthetic identifiers/digests. Provider erasure is represented
by a synchronous test double; no storage service or network request is used.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
from threading import Barrier
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from echograph.deletion_store import DeletionWorkerStore
from echograph.recording_store import RecordingStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_RESERVE = text("""SELECT echograph.reserve_hosted_upload(
    :p,:w,:k,:t,:size,CAST(:digest AS varchar))""")
_BEGIN = text("SELECT echograph.begin_hosted_upload(:p,:w,:k,:t)")
_MARK = text("""SELECT echograph.mark_hosted_upload_quiescent(
    :p,:w,:k,:t,:size,CAST(:digest AS varchar))""")
_RECOVER = text("SELECT echograph.recover_hosted_upload(:o,:w,:k,:t)")
_PROMOTE = text("""SELECT echograph.promote_hosted_upload(
    :p,:w,:k,:t,:recording,:size,CAST(:digest AS varchar),
    CAST(:filename AS varchar),CAST(:title AS varchar),CAST(:content_type AS varchar),
    :authorized,CAST(:duration AS double precision),:sample_rate,:channels,
    CAST(:codec AS text),CAST(:format AS text))""")
_REVOKE = text("SELECT echograph.workspace_revoke_member(:o,:w,:p)")


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class HostedUploadRecoveryTests(unittest.TestCase):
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
        cls.worker = DeletionWorkerStore(cls.eraser)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(
            owner, "Recovery integration"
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
        return dict(o=owner, p=owner, w=workspace, k=uuid4(), t=uuid4(),
                    recording=uuid4(), size=44, digest=sha256(uuid4().bytes).hexdigest(),
                    filename="fixture.wav", title="Fixture", content_type="audio/wav",
                    authorized=True, duration=1.0, sample_rate=8000, channels=1,
                    codec="pcm_s16le", format="wav") | overrides

    def call(self, statement, params, engine=None):
        with (engine or self.api).begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return conn.execute(statement, params).scalar_one()

    def reserve(self, params, started=True):
        self.assertEqual(self.call(_RESERVE, params), "reserved")
        if started:
            self.assertTrue(self.call(_BEGIN, params))

    def counts(self, workspace):
        with self.api.connect() as conn:
            return conn.execute(text("""SELECT count(*), coalesce(sum(size_bytes),0)
                FROM echograph.recording_allocations WHERE workspace_id=:w"""),
                {"w": workspace}).one()

    def reservation(self, params):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT started,quiescent_verified,size_bytes
                FROM echograph.hosted_upload_reservations WHERE object_key=:k
                AND workspace_id=:w AND principal_id=:p AND attempt_token=:t"""),
                params).one_or_none()

    def pending(self, params):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT workspace_id,size_bytes
                FROM echograph.pending_recording_deletions WHERE object_key=:k"""),
                params).one_or_none()

    def test_owner_can_cancel_exact_unstarted_ticket_even_after_uploader_revoked(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        editor = self.member(workspace, "editor")
        args = self.args(owner, workspace, p=contributor)
        self.reserve(args, started=False)
        self.assertTrue(self.call(_REVOKE, args))

        self.assertFalse(self.call(_MARK, args))
        for override in ({"o": contributor}, {"o": editor}, {"o": other},
                         {"w": other_workspace, "o": other},
                         {"k": uuid4()}, {"t": uuid4()}):
            self.assertEqual(self.call(_RECOVER, args | override), "unavailable")
            self.assertEqual(self.reservation(args), (False, False, 44))

        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertEqual(self.call(_RECOVER, args), "cancelled")
        self.assertIsNone(self.reservation(args))
        self.assertIsNone(self.pending(args))
        self.assertEqual(self.counts(workspace), (0, 0))
        self.assertEqual(self.call(_RECOVER, args), "unavailable")
        self.assertFalse(self.call(_BEGIN, args))

    def test_unmarked_started_reservation_cannot_be_recovered_by_age_or_wrong_ticket(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        args = self.args(owner, workspace, p=contributor)
        self.reserve(args)
        with self.admin.begin() as conn:
            conn.execute(text("""UPDATE echograph.hosted_upload_reservations
                SET created_at=clock_timestamp()-interval '90 days' WHERE object_key=:k"""), args)
        self.assertEqual(self.call(_RECOVER, args), "unavailable")
        for override in ({"p": owner}, {"p": other}, {"w": other_workspace},
                         {"k": uuid4()}, {"t": uuid4()}, {"size": 45},
                         {"digest": "f" * 64}):
            self.assertFalse(self.call(_MARK, args | override))
            self.assertEqual(self.reservation(args), (True, False, 44))
        self.assertTrue(self.call(_REVOKE, args))
        self.assertEqual(self.call(_RECOVER, args), "unavailable")
        self.assertFalse(self.call(_PROMOTE, args))
        self.assertEqual(self.reservation(args), (True, False, 44))
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertIsNone(self.pending(args))

    def test_exact_completion_after_revocation_allows_only_owner_to_queue_and_worker_to_ack(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        editor = self.member(workspace, "editor")
        viewer = self.member(workspace, "viewer")
        args = self.args(owner, workspace, p=contributor)
        self.reserve(args)
        self.assertTrue(self.call(_REVOKE, args))
        self.assertTrue(self.call(_MARK, args))
        self.assertFalse(self.call(_PROMOTE, args))
        self.assertEqual(self.reservation(args), (True, True, 44))
        for override in ({"o": contributor}, {"o": editor}, {"o": viewer}, {"o": other},
                         {"o": other, "w": other_workspace},
                         {"k": uuid4()}, {"t": uuid4()}):
            self.assertEqual(self.call(_RECOVER, args | override), "unavailable")
        self.assertEqual(self.call(_RECOVER, args), "queued")
        self.assertIsNone(self.reservation(args))
        self.assertEqual(self.pending(args), (workspace, 44))
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertEqual(self.call(_RECOVER, args), "unavailable")
        self.assertFalse(self.call(_MARK, args))
        self.assertFalse(self.call(_PROMOTE, args))
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace, k=args["k"])), "conflict")

        # Failed provider deletion must not release capacity. Only this
        # test double stands in for verified deletion; no actual storage I/O.
        calls = []

        class AmbiguousStorage:
            def delete(self, key):
                calls.append(key)
                raise RuntimeError("mock deletion outcome ambiguous")

        class VerifiedStorage:
            def delete(self, key):
                calls.append(key)

        with self.assertRaisesRegex(RuntimeError, "mock deletion outcome ambiguous"):
            self.worker.process_next(AmbiguousStorage())
        self.assertEqual(calls, [args["k"]])
        self.assertEqual(self.pending(args), (workspace, 44))
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertTrue(self.worker.process_next(VerifiedStorage()))
        self.assertEqual(calls, [args["k"], args["k"]])
        self.assertIsNone(self.pending(args))
        self.assertEqual(self.counts(workspace), (0, 0))

    def test_completion_and_recovery_transactions_fail_closed_on_rollback(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        with self.api.begin() as conn:
            self.assertTrue(conn.execute(_MARK, args).scalar_one())
            conn.rollback()
        self.assertEqual(self.reservation(args), (True, False, 44))
        self.assertEqual(self.call(_RECOVER, args), "unavailable")
        self.assertTrue(self.call(_MARK, args))
        with self.api.begin() as conn:
            self.assertEqual(conn.execute(_RECOVER, args).scalar_one(), "queued")
            conn.rollback()
        self.assertEqual(self.reservation(args), (True, True, 44))
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertIsNone(self.pending(args))
        self.assertEqual(self.call(_RECOVER, args), "queued")
        self.assertEqual(self.pending(args), (workspace, 44))

    def test_concurrent_promotion_and_recovery_exchange_ticket_exactly_once(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        self.assertTrue(self.call(_MARK, args))
        barrier = Barrier(2, timeout=10)

        def compete(operation):
            barrier.wait()
            return self.call(operation, args)

        with ThreadPoolExecutor(max_workers=2) as executor:
            promotion, recovery = list(executor.map(compete, (_PROMOTE, _RECOVER), timeout=20))
        self.assertIn((promotion, recovery), ((True, "unavailable"), (False, "queued")))
        self.assertIsNone(self.reservation(args))
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertEqual(len(self.recordings.list_recordings(owner, workspace)), int(promotion))
        self.assertEqual(self.pending(args), None if promotion else (workspace, 44))

    def test_concurrent_begin_and_unstarted_cancellation_cannot_both_win(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args, started=False)
        barrier = Barrier(2, timeout=10)

        def compete(operation):
            barrier.wait()
            return self.call(operation, args)

        with ThreadPoolExecutor(max_workers=2) as executor:
            begin, recovery = list(executor.map(compete, (_BEGIN, _RECOVER), timeout=20))
        self.assertIn((begin, recovery), ((True, "unavailable"), (False, "cancelled")))
        self.assertEqual(self.reservation(args), (True, False, 44) if begin else None)
        self.assertEqual(self.counts(workspace), (1, 44) if begin else (0, 0))
        self.assertIsNone(self.pending(args))

    def test_function_and_table_grants_and_repeatable_read_fail_closed(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        for engine in (self.analysis, self.eraser):
            for statement in (_MARK, _RECOVER):
                with self.assertRaises(DBAPIError) as error:
                    self.call(statement, args, engine)
                self.assertEqual(error.exception.orig.sqlstate, "42501")
        with self.assertRaises(DBAPIError) as error:
            self.call(text("""UPDATE echograph.hosted_upload_reservations
                SET quiescent_verified=true WHERE object_key=:k RETURNING quiescent_verified"""),
                args)
        self.assertEqual(error.exception.orig.sqlstate, "42501")
        with self.admin.connect() as conn:
            for signature in (
                "echograph.mark_hosted_upload_quiescent(uuid,uuid,uuid,uuid,integer,character varying)",
                "echograph.recover_hosted_upload(uuid,uuid,uuid,uuid)",
            ):
                # PUBLIC is ACL grantee 0, not a login role.
                self.assertFalse(conn.execute(text("""
                    SELECT EXISTS (SELECT 1
                    FROM pg_proc p CROSS JOIN LATERAL aclexplode(
                        coalesce(p.proacl,acldefault('f',p.proowner))) acl
                    WHERE p.oid=CAST(:signature AS regprocedure)
                      AND acl.grantee=0 AND acl.privilege_type='EXECUTE')
                """), {"signature": signature}).scalar_one())
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(_MARK, args).scalar_one())
                self.assertEqual(conn.execute(_RECOVER, args).scalar_one(), "unavailable")
        self.assertEqual(self.reservation(args), (True, False, 44))
        self.assertIsNone(self.pending(args))
        self.assertEqual(self.counts(workspace), (1, 44))


if __name__ == "__main__":
    unittest.main()
