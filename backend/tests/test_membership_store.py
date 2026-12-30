"""Owner-only workspace membership management against disposable PostgreSQL.

Only synthetic identifiers and labels; no provider operations or actual users.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from echograph.api import create_app
from echograph.graph_store import GraphStore
from echograph.workspace_store import WorkspaceStore


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class MembershipStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("disposable PostgreSQL echograph_test required")
        cls.admin = create_engine(url, hide_parameters=True)
        cls.addClassCleanup(cls.admin.dispose)
        cls.api = create_engine(url, hide_parameters=True)

        @event.listens_for(cls.api, "connect")
        def set_role(connection, _):
            with connection.cursor() as cursor:
                cursor.execute("SET ROLE echograph_workspace_runtime")
            connection.commit()

        cls.addClassCleanup(cls.api.dispose)
        cls.store = WorkspaceStore(cls.api)
        cls.graph = GraphStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = self.store.create_workspace(owner, "Membership test")["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"),
                             {"w": workspace})
        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role, active=True, principal=None):
        principal = principal or uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role,active)
                VALUES (:w,:p,:r,:a)"""), {"w": workspace, "p": principal, "r": role, "a": active})
        return principal

    def test_list_and_revoke_roles_scope_idempotence(self):
        owner, workspace = self.workspace()
        other_owner, other_workspace = self.workspace()
        editor = self.member(workspace, "editor")
        self.member(other_workspace, "editor", principal=editor)
        viewer = self.member(workspace, "viewer")
        contributor = self.member(workspace, "contributor")
        inactive = self.member(workspace, "owner", False)
        co_owner = self.member(workspace, "owner")
        outsider = uuid4()
        project = self.graph.create_project(owner, workspace, "Scoped graph")
        self.assertIsNotNone(project)
        self.assertIsNotNone(self.store.get_workspace(editor, workspace))
        self.assertTrue(self.graph.list_projects(editor, workspace))

        expected = {
            owner: ("owner", True), editor: ("editor", True), viewer: ("viewer", True),
            contributor: ("contributor", True), inactive: ("owner", False),
            co_owner: ("owner", True),
        }
        actual = self.store.list_members(owner, workspace)
        self.assertEqual({r["user_id"]: (r["role"], r["active"]) for r in actual}, expected)
        self.assertEqual([r["user_id"] for r in actual], sorted(expected))
        for actor in (editor, viewer, contributor, inactive, outsider, other_owner):
            self.assertIsNone(self.store.list_members(actor, workspace))
            self.assertFalse(self.store.revoke_member(actor, workspace, editor))
        self.assertIsNone(self.store.list_members(owner, other_workspace))
        for target in (owner, co_owner, inactive, other_owner, outsider):
            self.assertFalse(self.store.revoke_member(owner, workspace, target))
        self.assertFalse(self.store.revoke_member(owner, other_workspace, editor))

        for target in (editor, viewer, contributor):
            self.assertTrue(self.store.revoke_member(owner, workspace, target))
            self.assertTrue(self.store.revoke_member(owner, workspace, target))
            self.assertIsNone(self.store.get_workspace(target, workspace))
            self.assertEqual(self.store.list_workspaces(target),
                             [{"id": other_workspace, "name": "Membership test"}] if target == editor else [])
            self.assertIsNone(self.graph.list_projects(target, workspace))
            self.assertIsNone(self.graph.create_project(target, workspace, "Denied"))
        self.assertIsNotNone(self.store.get_workspace(editor, other_workspace))
        self.assertIsNotNone(self.store.get_workspace(owner, workspace))
        self.assertEqual(self.graph.list_projects(owner, workspace), [{"id": project, "name": "Scoped graph"}])
        actual = self.store.list_members(owner, workspace)
        self.assertEqual({r["user_id"]: (r["role"], r["active"]) for r in actual},
                         {key: (role, False if key in (editor, viewer, contributor) else active)
                          for key, (role, active) in expected.items()})

    def test_http_workflow_with_runtime_role(self):
        owner, workspace = self.workspace()
        other_owner, other_workspace = self.workspace()
        editor = self.member(workspace, "editor")
        self.member(other_workspace, "editor", principal=editor)
        client = TestClient(create_app(
            self.store, {"owner": owner, "editor": editor, "other": other_owner}.get,
            graph_store=self.graph, membership_management=True))
        self.addCleanup(client.close)
        members = f"/api/workspaces/{workspace}/members"
        revoke = f"{members}/{editor}/revoke"

        def request(method, path, identity, expected):
            response = client.request(method, path, headers={"Authorization": f"Bearer {identity}"})
            self.assertEqual(response.status_code, expected, response.text)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            return response

        self.assertEqual(client.get(members).status_code, 401)
        response = request("GET", members, "owner", 200)
        self.assertEqual({row["user_id"]: row["active"] for row in response.json()},
                         {str(owner): True, str(editor): True})
        for denied in ("editor", "other"):
            request("GET", members, denied, 404)
            request("POST", revoke, denied, 404)
        request("POST", f"{members}/{owner}/revoke", "owner", 404)
        workspace_path = f"/api/workspaces/{workspace}"
        request("GET", workspace_path, "editor", 200)
        self.assertIsNotNone(self.graph.create_project(owner, workspace, "Private"))
        request("GET", f"{workspace_path}/projects", "editor", 200)
        request("POST", revoke, "owner", 204)
        request("POST", revoke, "owner", 204)
        request("GET", workspace_path, "editor", 404)
        request("GET", f"{workspace_path}/projects", "editor", 404)
        request("GET", f"/api/workspaces/{other_workspace}", "editor", 200)
        response = request("GET", members, "owner", 200)
        self.assertEqual({row["user_id"]: row["active"] for row in response.json()},
                         {str(owner): True, str(editor): False})

    def test_oversized_inventory_fails_closed_but_revoke_remains_available(self):
        owner, workspace = self.workspace()
        rows = [{"w": workspace, "p": uuid4()} for _ in range(99)]
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,'viewer')"""), rows)
        self.assertEqual(len(self.store.list_members(owner, workspace)), 100)
        self.member(workspace, "viewer")
        with self.assertRaisesRegex(ValueError, "inventory unavailable"):
            self.store.list_members(owner, workspace)
        self.assertIsNone(self.store.list_members(rows[0]["p"], workspace))
        self.assertTrue(self.store.revoke_member(owner, workspace, rows[0]["p"]))

    def test_concurrent_revoke_does_not_touch_other_memberships(self):
        owner, workspace = self.workspace()
        co_owner = self.member(workspace, "owner")
        editor = self.member(workspace, "editor")
        viewer = self.member(workspace, "viewer")
        barrier = Barrier(2)

        def revoke(actor):
            barrier.wait(timeout=5)
            return self.store.revoke_member(actor, workspace, editor)

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(revoke, [owner, co_owner])), [True, True])
        self.assertIsNone(self.store.get_workspace(editor, workspace))
        self.assertIsNotNone(self.store.get_workspace(viewer, workspace))

    def test_runtime_has_only_function_access_for_revocation(self):
        owner, workspace = self.workspace()
        editor = self.member(workspace, "editor")
        params = {"w": workspace, "p": owner, "t": editor}
        for statement in (
            "UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:t",
            "DELETE FROM echograph.workspace_memberships WHERE workspace_id=:w AND user_id=:t",
        ):
            with self.assertRaises(DBAPIError), self.api.begin() as conn:
                conn.execute(text(statement), params)
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(
                    text("SELECT echograph.workspace_revoke_member(:p,:w,:t)"), params).scalar_one())
        self.assertIsNotNone(self.store.get_workspace(editor, workspace))
        with self.admin.begin() as conn:
            public_execute = conn.execute(text("""
                SELECT EXISTS(
                    SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                    CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                    WHERE n.nspname='echograph' AND p.proname IN ('workspace_list_members','workspace_revoke_member')
                    AND a.grantee=0 AND a.privilege_type='EXECUTE'
                )
            """)).scalar_one()
        self.assertFalse(public_execute)


class MembershipContractTests(unittest.TestCase):
    def test_invalid_identifiers_fail_before_io(self):
        store = WorkspaceStore(None)
        key = uuid4()
        for args in (("bad", key), (key, "bad")):
            with self.assertRaises(ValueError):
                store.list_members(*args)
        for args in (("bad", key, key), (key, "bad", key), (key, key, "bad")):
            with self.assertRaises(ValueError):
                store.revoke_member(*args)
