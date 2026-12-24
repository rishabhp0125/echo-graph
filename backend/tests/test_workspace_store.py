"""Integration checks only against an explicitly configured disposable test DB.

Apply migrations/001_workspaces.sql before invoking the unit-test discovery.
The tests insert unique UUIDs; they do not truncate or drop any tables.
"""
import os
import unittest
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(_TEST_URL, "TEST_DATABASE_URL is unset; PostgreSQL tests not run")
class WorkspaceStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("integration tests require disposable PostgreSQL echograph_test")
        cls.engine = create_engine(url)
        cls.addClassCleanup(cls.engine.dispose)
        cls.store = WorkspaceStore(cls.engine)
        with cls.engine.connect() as conn:
            # Confirm the migration and constraints exist in the intended test database.
            conn.execute(text("SELECT id FROM echograph.workspaces LIMIT 0"))
            conn.execute(text("SELECT workspace_id FROM echograph.workspace_memberships LIMIT 0"))

    def test_create_workspace_grants_persisted_owner(self):
        owner = uuid4()
        workspace = self.store.create_workspace(owner, "  Practice  ")
        self.assertEqual(workspace["name"], "Practice")
        self.assertEqual(self.store.get_workspace(owner, workspace["id"]), workspace)
        with self.engine.connect() as conn:
            row = conn.execute(
                text("""SELECT user_id, role, active FROM echograph.workspace_memberships
                        WHERE workspace_id = :workspace"""),
                {"workspace": workspace["id"]},
            ).one()
        self.assertEqual((row.user_id, row.role, row.active), (owner, "owner", True))

    def test_failed_owner_insert_rolls_back_workspace(self):
        name = f"rollback-{uuid4()}"

        def fail_owner_insert(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO echograph.workspace_memberships"):
                raise RuntimeError("simulated membership insert failure")

        event.listen(self.engine, "before_cursor_execute", fail_owner_insert)
        try:
            with self.assertRaisesRegex(RuntimeError, "membership insert failure"):
                self.store.create_workspace(uuid4(), name)
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_owner_insert)
        with self.engine.connect() as conn:
            count = conn.execute(
                text("SELECT count(*) FROM echograph.workspaces WHERE name = :name"),
                {"name": name},
            ).scalar_one()
        self.assertEqual(count, 0)

    def test_workspace_isolation_and_missing_membership(self):
        owner_a, owner_b = uuid4(), uuid4()
        workspace_a = self.store.create_workspace(owner_a, "First")
        workspace_b = self.store.create_workspace(owner_b, "Second")
        self.assertEqual(self.store.list_workspaces(owner_a), [workspace_a])
        self.assertEqual(self.store.list_workspaces(owner_b), [workspace_b])
        self.assertIsNone(self.store.get_workspace(owner_b, workspace_a["id"]))
        self.assertIsNone(self.store.get_workspace(owner_a, workspace_b["id"]))
        self.assertIsNone(self.store.get_workspace(owner_a, uuid4()))
        self.assertEqual(self.store.list_workspaces(uuid4()), [])

    def test_granted_viewer_and_revoked_membership(self):
        owner, viewer = uuid4(), uuid4()
        workspace = self.store.create_workspace(owner, "Shared")
        params = {"workspace": workspace["id"], "user": viewer}
        with self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id, user_id, role) VALUES (:workspace, :user, 'viewer')"""), params)
        self.assertEqual(self.store.get_workspace(viewer, workspace["id"]), workspace)
        self.assertEqual(self.store.list_workspaces(viewer), [workspace])
        with self.engine.begin() as conn:
            conn.execute(text("""UPDATE echograph.workspace_memberships SET active = false
                WHERE workspace_id = :workspace AND user_id = :user"""), params)
        self.assertIsNone(self.store.get_workspace(viewer, workspace["id"]))
        self.assertEqual(self.store.list_workspaces(viewer), [])
        self.assertEqual(self.store.get_workspace(owner, workspace["id"]), workspace)

    def test_invalid_role_and_duplicate_membership_rejected(self):
        owner = uuid4()
        workspace = self.store.create_workspace(owner, "Constraints")
        with self.assertRaises(IntegrityError), self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id, user_id, role) VALUES (:workspace, :user, 'admin')"""),
                {"workspace": workspace["id"], "user": uuid4()})
        with self.assertRaises(IntegrityError), self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id, user_id, role) VALUES (:workspace, :user, 'viewer')"""),
                {"workspace": workspace["id"], "user": owner})
        self.assertEqual(self.store.list_workspaces(owner), [workspace])

    def test_orphan_membership_rejected(self):
        with self.assertRaises(IntegrityError), self.engine.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id, user_id, role) VALUES (:workspace, :user, 'viewer')"""),
                {"workspace": uuid4(), "user": uuid4()})

    def test_workspaces_with_invalid_names_rejected(self):
        owner = uuid4()
        for name in ("", "   ", "x" * 121, "bad\x00name"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.create_workspace(owner, name)
        self.assertEqual(self.store.list_workspaces(owner), [])

    def test_private_schema_disallows_public_usage(self):
        with self.engine.connect() as conn:
            public_schema_grant = conn.execute(text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_namespace n
                    CROSS JOIN LATERAL aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
                    WHERE n.nspname = 'echograph' AND a.grantee = 0
                )
            """)).scalar_one()
            self.assertFalse(public_schema_grant)
            public_table_grants = conn.execute(text("""
                SELECT EXISTS (
                    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    CROSS JOIN LATERAL aclexplode(COALESCE(c.relacl, acldefault('r', c.relowner))) a
                    WHERE n.nspname = 'echograph' AND c.relkind = 'r' AND a.grantee = 0
                )
            """)).scalar_one()
            self.assertFalse(public_table_grants)


if __name__ == "__main__":
    unittest.main()
