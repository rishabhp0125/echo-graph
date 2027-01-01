"""Bounded owner-scoped recovery discovery on disposable PostgreSQL only.

Synthetic identifiers/digests only. No provider requests or deletion work run.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from hashlib import sha256
import os
from threading import Barrier
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from echograph.hosted_upload_reservations import (
    HostedRecoveryCandidate,
    HostedUploadReservations,
)
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_RESERVE = text("""SELECT echograph.reserve_hosted_upload(
    :p,:w,:k,:t,:size,CAST(:digest AS varchar))""")
_BEGIN = text("SELECT echograph.begin_hosted_upload(:p,:w,:k,:t)")
_MARK = text("""SELECT echograph.mark_hosted_upload_quiescent(
    :p,:w,:k,:t,:size,CAST(:digest AS varchar))""")
_LIST = text("""SELECT * FROM echograph.list_hosted_upload_recovery_candidates(
    :o,:w,:limit)""")
_RECOVER = text("""SELECT echograph.recover_discovered_hosted_upload(
    :o,:w,:k,:t,CAST(:state AS text))""")


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class HostedUploadRecoveryDiscoveryTests(unittest.TestCase):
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
        cls.store = HostedUploadReservations(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(
            owner, "Discovery integration"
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

    def call(self, statement, params, engine=None):
        with (engine or self.api).begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return conn.execute(statement, params).scalar_one()

    def reserve(self, owner, workspace, state="unstarted", principal=None):
        params = dict(o=owner, p=principal or owner, w=workspace, k=uuid4(),
                      t=uuid4(), size=44, digest=sha256(uuid4().bytes).hexdigest(),
                      state=state)
        self.assertEqual(self.call(_RESERVE, params), "reserved")
        if state != "unstarted":
            self.assertTrue(self.call(_BEGIN, params))
        if state == "verified_quiescent":
            self.assertTrue(self.call(_MARK, params))
        return params

    def state(self, params):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT started,quiescent_verified
                FROM echograph.hosted_upload_reservations WHERE object_key=:k"""),
                params).one_or_none()

    def pending(self, params):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT workspace_id,size_bytes
                FROM echograph.pending_recording_deletions WHERE object_key=:k"""),
                params).one_or_none()

    def allocations(self, workspace):
        with self.api.connect() as conn:
            return conn.execute(text("""SELECT count(*),coalesce(sum(size_bytes),0)
                FROM echograph.recording_allocations WHERE workspace_id=:w"""),
                {"w": workspace}).one()

    def candidate(self, params):
        return HostedRecoveryCandidate(workspace_id=params["w"], object_key=params["k"],
                                       attempt_token=params["t"],
                                       recovery_state=params["state"])

    def raw_list(self, owner, workspace, limit):
        with self.api.begin() as conn:
            return conn.execute(_LIST, {"o": owner, "w": workspace,
                                       "limit": limit}).all()

    def test_listing_filters_uncertain_and_other_workspaces_then_orders_and_limits(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        # Ten allocations exercise the cap, including a started, unverified row.
        uncertain = self.reserve(owner, workspace, "unverified")
        self.reserve(other, other_workspace, "verified_quiescent")
        eligible = [self.reserve(owner, workspace,
                    "verified_quiescent" if n % 2 else "unstarted") for n in range(9)]
        # The unverified reservation is deliberately older; ties between three
        # eligible candidates must have deterministic UUID ordering.
        with self.admin.begin() as conn:
            conn.execute(text("""UPDATE echograph.hosted_upload_reservations
                SET created_at='2000-01-01T00:00:00Z' WHERE object_key=:k"""), uncertain)
            for p in eligible[:3]:
                conn.execute(text("""UPDATE echograph.hosted_upload_reservations
                    SET created_at='2000-01-02T00:00:00Z' WHERE object_key=:k"""), p)
        expected = sorted(eligible[:3], key=lambda p: p["k"]) + eligible[3:]
        results = self.store.list_recovery_candidates(owner, workspace)
        self.assertEqual(results, [self.candidate(p) for p in expected])
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace, limit=2),
                         results[:2])
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace, limit=1),
                         results[:1])
        for limit in (None, -1, 0, 11, 100000):
            self.assertEqual(self.raw_list(owner, workspace, limit), [])
        self.assertEqual(self.allocations(workspace), (10, 440))
        self.assertEqual(self.state(uncertain), (True, False))

        # Minimal internal shape: no principal, size, digest, filename, bytes
        # or timestamps in discovery, and identifiers omitted from repr.
        self.assertEqual({f.name for f in fields(HostedRecoveryCandidate)},
                         {"workspace_id", "object_key", "attempt_token", "recovery_state"})
        with self.api.begin() as conn:
            sql_result = conn.execute(_LIST, {"o": owner, "w": workspace, "limit": 10})
            self.assertEqual(tuple(sql_result.keys()),
                             ("object_key", "attempt_token", "recovery_state"))
        for candidate in results:
            for secret in (candidate.workspace_id, candidate.object_key, candidate.attempt_token):
                self.assertNotIn(str(secret), repr(candidate))

    def test_owner_authorization_is_current_at_listing_and_recovery(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        viewer = self.member(workspace, "viewer")
        editor = self.member(workspace, "editor")
        inactive_owner = self.member(workspace, "owner", active=False)
        target = self.reserve(owner, workspace, "verified_quiescent", principal=contributor)
        candidate = self.store.list_recovery_candidates(owner, workspace)[0]
        self.assertEqual(candidate, self.candidate(target))

        for rejected in (other, contributor, viewer, editor, inactive_owner, uuid4()):
            with self.subTest(principal=str(rejected)):
                self.assertEqual(self.store.list_recovery_candidates(rejected, workspace), [])
                self.assertEqual(self.store.recover_candidate(rejected, candidate), "unavailable")
        self.assertEqual(self.store.list_recovery_candidates(owner, other_workspace), [])
        self.assertEqual(self.store.recover_candidate(
            other, replace(candidate, workspace_id=other_workspace)), "unavailable")
        for mismatched in (replace(candidate, attempt_token=uuid4()),
                           replace(candidate, object_key=uuid4())):
            self.assertEqual(self.store.recover_candidate(owner, mismatched), "unavailable")

        # Direct admin deactivation simulates a previously listed owner's
        # authorization being lost between discovery and recovery.
        with self.admin.begin() as conn:
            conn.execute(text("""UPDATE echograph.workspace_memberships SET active=false
                WHERE workspace_id=:w AND user_id=:o"""), target)
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace), [])
        self.assertEqual(self.store.recover_candidate(owner, candidate), "unavailable")
        self.assertEqual(self.state(target), (True, True))
        self.assertIsNone(self.pending(target))

    def test_stale_unstarted_candidate_cannot_queue_after_state_change(self):
        owner, workspace = self.workspace()
        target = self.reserve(owner, workspace)
        candidate = self.store.list_recovery_candidates(owner, workspace)[0]
        self.assertEqual(candidate.recovery_state, "unstarted")
        self.assertTrue(self.call(_BEGIN, target))
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace), [])
        self.assertEqual(self.store.recover_candidate(owner, candidate), "unavailable")
        self.assertTrue(self.call(_MARK, target))
        # Fresh proof of quiescence doesn't authorize changing the operation
        # originally selected from discovery.
        self.assertEqual(self.store.recover_candidate(owner, candidate), "unavailable")
        self.assertEqual(self.state(target), (True, True))
        self.assertIsNone(self.pending(target))
        fresh = self.store.list_recovery_candidates(owner, workspace)[0]
        self.assertEqual(fresh.recovery_state, "verified_quiescent")
        self.assertEqual(self.store.recover_candidate(owner, fresh), "queued")
        self.assertIsNone(self.state(target))
        self.assertEqual(self.pending(target), (workspace, 44))
        self.assertEqual(self.allocations(workspace), (1, 44))
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace), [])
        self.assertEqual(self.store.recover_candidate(owner, fresh), "unavailable")

    def test_discovered_unstarted_cancellation_releases_only_safe_capacity(self):
        owner, workspace = self.workspace()
        target = self.reserve(owner, workspace)
        uncertain = self.reserve(owner, workspace, "unverified")
        candidate = self.store.list_recovery_candidates(owner, workspace)[0]
        self.assertEqual(self.store.recover_candidate(owner, candidate), "cancelled")
        self.assertIsNone(self.state(target))
        self.assertIsNone(self.pending(target))
        self.assertFalse(self.call(_BEGIN, target))
        self.assertEqual(self.store.recover_candidate(owner, candidate), "unavailable")
        self.assertEqual(self.allocations(workspace), (1, 44))
        self.assertEqual(self.state(uncertain), (True, False))

    def test_recovery_rollback_preserves_candidate_and_quota(self):
        owner, workspace = self.workspace()
        target = self.reserve(owner, workspace, "verified_quiescent")
        with self.api.begin() as conn:
            self.assertEqual(conn.execute(_RECOVER, target).scalar_one(), "queued")
            conn.rollback()
        self.assertEqual(self.state(target), (True, True))
        self.assertEqual(self.allocations(workspace), (1, 44))
        self.assertIsNone(self.pending(target))
        self.assertEqual(self.store.list_recovery_candidates(owner, workspace),
                         [self.candidate(target)])

    def test_concurrent_begin_and_discovered_cancel_cannot_both_win(self):
        owner, workspace = self.workspace()
        target = self.reserve(owner, workspace)
        candidate = self.store.list_recovery_candidates(owner, workspace)[0]
        barrier = Barrier(2, timeout=10)

        def begin():
            barrier.wait()
            return self.call(_BEGIN, target)

        def recover():
            barrier.wait()
            return self.store.recover_candidate(owner, candidate)

        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.submit(begin), executor.submit(recover)
            result = (first.result(timeout=15), second.result(timeout=15))
        self.assertIn(result, ((True, "unavailable"), (False, "cancelled")))
        self.assertEqual(self.state(target), (True, False) if result[0] else None)
        self.assertEqual(self.allocations(workspace), (1, 44) if result[0] else (0, 0))
        self.assertIsNone(self.pending(target))

    def test_function_privileges_invalid_state_and_isolation_fail_closed(self):
        owner, workspace = self.workspace()
        target = self.reserve(owner, workspace)
        for engine in (self.analysis, self.eraser):
            for statement in (_LIST, _RECOVER):
                with self.assertRaises(DBAPIError) as error:
                    self.call(statement, target | {"limit": 10}, engine)
                self.assertEqual(error.exception.orig.sqlstate, "42501")
        with self.api.connect() as conn:
            with self.assertRaises(DBAPIError) as error:
                conn.execute(text("SELECT object_key FROM echograph.hosted_upload_reservations"))
            self.assertEqual(error.exception.orig.sqlstate, "42501")
        with self.admin.connect() as conn:
            for signature in (
                "echograph.list_hosted_upload_recovery_candidates(uuid,uuid,integer)",
                "echograph.recover_discovered_hosted_upload(uuid,uuid,uuid,uuid,text)",
            ):
                self.assertFalse(conn.execute(text("""SELECT EXISTS (SELECT 1
                    FROM pg_proc p CROSS JOIN LATERAL aclexplode(
                        coalesce(p.proacl,acldefault('f',p.proowner))) acl
                    WHERE p.oid=CAST(:signature AS regprocedure)
                      AND acl.grantee=0 AND acl.privilege_type='EXECUTE')"""),
                    {"signature": signature}).scalar_one())
        for state in (None, "unknown", "verified_quiescent"):
            self.assertEqual(self.call(_RECOVER, target | {"state": state}), "unavailable")
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertEqual(conn.execute(_LIST, target | {"limit": 10}).all(), [])
                self.assertEqual(conn.execute(_RECOVER, target).scalar_one(), "unavailable")
        self.assertEqual(self.state(target), (False, False))
        self.assertIsNone(self.pending(target))


if __name__ == "__main__":
    unittest.main()
