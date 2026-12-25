"""Workspace quota, bounded list, and DB role integration on a disposable DB.

Requires migrations 001 and 002. The disposable test administrator needs
SET ROLE permission for the NOLOGIN group created by migration 002.
"""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from echograph.workspace_limits import (
    MAX_OWNED_WORKSPACES,
    MAX_WORKSPACE_OFFSET,
    MAX_WORKSPACE_PAGE_SIZE,
    WorkspaceQuotaExceeded,
)
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(_TEST_URL, "TEST_DATABASE_URL is unset; PostgreSQL tests not run")
class WorkspaceLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.url = make_url(_TEST_URL)
        if cls.url.get_backend_name() != "postgresql" or cls.url.database != "echograph_test":
            raise ValueError("integration tests require disposable PostgreSQL echograph_test")
        cls.engine = create_engine(cls.url, hide_parameters=True)
        cls.addClassCleanup(cls.engine.dispose)
        cls.store = WorkspaceStore(cls.engine)

    def test_creation_quota_per_principal_and_revoked_owner_counts(self):
        owner = uuid4()
        for index in range(MAX_OWNED_WORKSPACES):
            self.store.create_workspace(owner, f"Workspace {index}")
        with self.assertRaises(WorkspaceQuotaExceeded):
            self.store.create_workspace(owner, "Quota overflow")
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE echograph.workspace_memberships SET active=false WHERE user_id=:id"),
                {"id": owner},
            )
        self.assertEqual(self.store.list_workspaces(owner), [])
        with self.assertRaises(WorkspaceQuotaExceeded):
            self.store.create_workspace(owner, "Revocation does not release quota")
        other = uuid4()
        other_workspace = self.store.create_workspace(other, "Other owner")
        self.assertEqual(self.store.list_workspaces(other), [other_workspace])
        with self.engine.connect() as conn:
            count = conn.execute(
                text("SELECT count(*) FROM echograph.workspace_memberships WHERE user_id=:id"),
                {"id": owner},
            ).scalar_one()
        self.assertEqual(count, MAX_OWNED_WORKSPACES)

    def test_concurrent_creates_cannot_exceed_quota(self):
        owner = uuid4()
        count = MAX_OWNED_WORKSPACES + 1
        barrier = Barrier(count, timeout=15)

        def create(index):
            barrier.wait()
            try:
                return self.store.create_workspace(owner, f"Concurrent {index}")
            except WorkspaceQuotaExceeded:
                return None

        with ThreadPoolExecutor(max_workers=count) as executor:
            results = list(executor.map(create, range(count), timeout=30))
        successes = [row for row in results if row is not None]
        self.assertEqual(len(successes), MAX_OWNED_WORKSPACES)
        self.assertEqual(
            {row["id"] for row in successes},
            {row["id"] for row in self.store.list_workspaces(owner)},
        )

    def test_list_pages_are_bounded_and_membership_scoped(self):
        owner, stranger = uuid4(), uuid4()
        rows = [self.store.create_workspace(owner, f"Page {i}") for i in range(3)]
        self.store.create_workspace(stranger, "Private")
        self.assertEqual(self.store.list_workspaces(owner, limit=2), rows[:2])
        self.assertEqual(self.store.list_workspaces(owner, limit=2, offset=2), rows[2:])
        self.assertEqual(self.store.list_workspaces(owner, limit=2, offset=3), [])
        self.assertEqual(self.store.list_workspaces(owner, offset=MAX_WORKSPACE_OFFSET), [])
        for kwargs in (
            {"limit": 0}, {"limit": MAX_WORKSPACE_PAGE_SIZE + 1},
            {"limit": True}, {"limit": 1.5},
            {"offset": -1}, {"offset": MAX_WORKSPACE_OFFSET + 1},
            {"offset": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.store.list_workspaces(owner, **kwargs)

    def test_runtime_role_can_use_store_but_not_admin_operations(self):
        # A real privilege boundary, not merely a query against the admin role.
        runtime_engine = create_engine(self.url, hide_parameters=True)
        self.addCleanup(runtime_engine.dispose)

        @event.listens_for(runtime_engine, "connect")
        def set_runtime_role(connection, _):
            with connection.cursor() as cursor:
                cursor.execute("SET ROLE echograph_workspace_runtime")
            connection.commit()

        with self.engine.connect() as conn:
            role = conn.execute(text("""
                SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole,
                       rolreplication, rolbypassrls
                FROM pg_roles WHERE rolname='echograph_workspace_runtime'
            """)).one()
            self.assertEqual(tuple(role), (False,) * 6)

        with runtime_engine.connect() as conn:
            self.assertEqual(
                conn.execute(text("SELECT current_user")).scalar_one(),
                "echograph_workspace_runtime",
            )
        runtime_store = WorkspaceStore(runtime_engine)
        owner = uuid4()
        row = runtime_store.create_workspace(owner, "Least privilege")
        self.assertEqual(runtime_store.list_workspaces(owner), [row])
        self.assertEqual(runtime_store.get_workspace(owner, row["id"]), row)
        self.assertIsNone(runtime_store.get_workspace(uuid4(), row["id"]))

        prohibited = (
            "UPDATE echograph.workspaces SET name='forbidden' WHERE id=:id",
            "DELETE FROM echograph.workspaces WHERE id=:id",
            "UPDATE echograph.workspace_memberships SET role='viewer' WHERE workspace_id=:id",
            "DELETE FROM echograph.workspace_memberships WHERE workspace_id=:id",
            "INSERT INTO echograph.workspaces (id,name,created_at) VALUES (:id,'forbidden',now())",
        )
        for statement in prohibited:
            with self.subTest(statement=statement):
                with self.assertRaises(DBAPIError) as error, runtime_engine.begin() as conn:
                    conn.execute(text(statement), {"id": uuid4()})
                self.assertEqual(error.exception.orig.sqlstate, "42501")  # insufficient_privilege
        with self.assertRaises(DBAPIError) as error, runtime_engine.begin() as conn:
            conn.execute(text("CREATE TABLE echograph.forbidden_test (id int)"))
        self.assertEqual(error.exception.orig.sqlstate, "42501")


if __name__ == "__main__":
    unittest.main()
