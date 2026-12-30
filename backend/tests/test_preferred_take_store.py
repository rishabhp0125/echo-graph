"""Preferred take access, scoping, and erasure; synthetic metadata only."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from echograph.api import create_app
from echograph.deletion_store import DeletionStore
from echograph.graph_store import GraphStore
from echograph.version_graph import GraphError, VersionScope

import test_graph_store as fixtures


class PreferredTakeContractTests(unittest.TestCase):
    def test_validation_and_projection(self):
        store = GraphStore(None)
        actor, version = uuid4(), uuid4()
        scope = VersionScope(uuid4(), uuid4(), uuid4())
        store._read = Mock(return_value=None)
        store._write = Mock(return_value=True)
        with self.assertRaises(GraphError):
            store.get_preferred_take("invalid", scope)
        with self.assertRaises(GraphError):
            store.set_preferred_take(actor, "invalid", version)
        with self.assertRaises(GraphError):
            store.set_preferred_take(actor, scope, "invalid")
        store._read.assert_not_called()
        store._write.assert_not_called()
        self.assertIsNone(store.get_preferred_take(actor, scope))
        store._read.return_value = {"version_id": None}
        self.assertEqual(store.get_preferred_take(actor, scope), {"version_id": None})
        store._read.return_value = {"version_id": str(version), "internal": "omit"}
        self.assertEqual(store.get_preferred_take(actor, scope), {"version_id": version})
        self.assertEqual(store.set_preferred_take(actor, scope, version), {"version_id": version})
        self.assertEqual(store.set_preferred_take(actor, scope, None), {"version_id": None})
        store._write.return_value = False
        self.assertIsNone(store.set_preferred_take(actor, scope, None))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class PreferredTakeStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GraphStoreTests.setUpClass.__func__(cls)

    workspace = fixtures.GraphStoreTests.workspace
    member = fixtures.GraphStoreTests.member
    recording = fixtures.GraphStoreTests.recording
    scope = fixtures.GraphStoreTests.scope

    def new_version(self, owner, scope):
        recording = self.recording(owner, scope.workspace_id)
        version = self.store.add_version(owner, scope, recording)
        self.assertIsNotNone(version)
        return recording, version

    def test_roles_scope_and_revocation(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        outsider, other_workspace = self.workspace()
        other_scope = self.scope(outsider, other_workspace)
        _, other_version = self.new_version(outsider, other_scope)
        project2 = self.store.create_project(owner, workspace, "Different project")
        idea2 = self.store.create_idea(owner, workspace, project2, "Different idea")
        project_scope = VersionScope(workspace, project2, idea2)
        _, project_version = self.new_version(owner, project_scope)
        idea3 = self.store.create_idea(owner, workspace, scope.project_id, "Different idea")
        idea_scope = VersionScope(workspace, scope.project_id, idea3)
        _, idea_version = self.new_version(owner, idea_scope)
        _, version = self.new_version(owner, scope)
        viewer = self.member(workspace, "viewer")
        editor = self.member(workspace, "editor")
        contributor = self.member(workspace, "contributor")
        inactive = self.member(workspace, "owner", False)

        for actor in (owner, viewer, editor, contributor):
            self.assertEqual(self.store.get_preferred_take(actor, scope), {"version_id": None})
        for denied in (outsider, inactive):
            self.assertIsNone(self.store.get_preferred_take(denied, scope))
        for denied in (outsider, inactive, viewer, contributor):
            self.assertIsNone(self.store.set_preferred_take(denied, scope, version))
            self.assertIsNone(self.store.set_preferred_take(denied, scope, None))
        for invalid in (other_version, project_version, idea_version, uuid4()):
            self.assertIsNone(self.store.set_preferred_take(owner, scope, invalid))
        self.assertIsNone(self.store.get_preferred_take(owner, other_scope))
        self.assertIsNone(self.store.set_preferred_take(owner, other_scope, other_version))
        self.assertIsNone(self.store.set_preferred_take(owner, other_scope, None))
        mismatched = VersionScope(workspace, scope.project_id, idea2)
        self.assertIsNone(self.store.get_preferred_take(owner, mismatched))
        self.assertIsNone(self.store.set_preferred_take(owner, mismatched, None))
        self.assertEqual(self.store.set_preferred_take(editor, scope, version), {"version_id": version})
        self.assertEqual(self.store.get_preferred_take(viewer, scope), {"version_id": version})
        with self.admin.begin() as conn:
            conn.execute(text(
                "UPDATE echograph.workspace_memberships SET active=false "
                "WHERE workspace_id=:w AND user_id IN (:v,:e)"
            ), {"w": workspace, "v": viewer, "e": editor})
        self.assertIsNone(self.store.get_preferred_take(viewer, scope))
        self.assertIsNone(self.store.get_preferred_take(editor, scope))
        self.assertIsNone(self.store.set_preferred_take(editor, scope, None))
        self.assertEqual(self.store.get_preferred_take(owner, scope), {"version_id": version})

    def test_set_switch_clear_idempotence_and_history(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        self.assertEqual(self.store.set_preferred_take(owner, scope, None), {"version_id": None})
        _, first = self.new_version(owner, scope)
        _, second = self.new_version(owner, scope)
        self.assertTrue(self.store.link_manually(owner, scope, first, second))
        graph = self.store.get_graph(owner, scope)
        first_note = self.store.add_annotation(owner, scope, first, previous_id=None, at_ms=0,
                                               kind="note", text="Keep")
        for target in (first, first, second, second, None, None, first):
            self.assertEqual(self.store.set_preferred_take(owner, scope, target), {"version_id": target})
            self.assertEqual(self.store.get_preferred_take(owner, scope), {"version_id": target})
        self.assertEqual(self.store.get_graph(owner, scope), graph)
        self.assertEqual(self.store.list_annotations(owner, scope, first), [first_note])
        with self.admin.begin() as conn:
            self.assertEqual(conn.execute(text(
                "SELECT count(*) FROM echograph.preferred_takes WHERE workspace_id=:w"
            ), {"w": workspace}).scalar_one(), 1)

    def test_http_with_runtime_role_scope_revocation_and_erasure(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        recording, version = self.new_version(owner, scope)
        viewer = self.member(workspace, "viewer")
        outsider, other_workspace = self.workspace()
        other_scope = self.scope(outsider, other_workspace)
        _, other_version = self.new_version(outsider, other_scope)
        client = TestClient(create_app(None, {"owner": owner, "viewer": viewer,
                                             "outsider": outsider}.get, graph_store=self.store))
        self.addCleanup(client.close)
        base = f"/api/workspaces/{workspace}/projects/{scope.project_id}/ideas/{scope.idea_id}/preferred-take"

        def check(method, actor, expected, *, value=None, body=None):
            kwargs = {} if body is None else {"json": body}
            response = client.request(method, base, headers={"Authorization": f"Bearer {actor}"}, **kwargs)
            self.assertEqual(response.status_code, expected, response.text)
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            if expected == 200:
                self.assertEqual(response.json(), {"version_id": value})

        self.assertEqual(client.get(base).status_code, 401)
        check("GET", "owner", 200)
        check("GET", "outsider", 404)
        check("POST", "viewer", 404, body={"version_id": str(version)})
        check("POST", "owner", 404, body={"version_id": str(other_version)})
        check("POST", "owner", 200, value=str(version), body={"version_id": str(version)})
        check("GET", "viewer", 200, value=str(version))
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id=:v"),
                         {"w": workspace, "v": viewer})
        check("GET", "viewer", 404)
        check("POST", "viewer", 404, body={"version_id": None})
        self.assertTrue(DeletionStore(self.api).request(owner, workspace, recording))
        check("GET", "owner", 200)
        check("POST", "owner", 404, body={"version_id": str(version)})
        check("POST", "owner", 200, body={"version_id": None})

    def test_recording_erasure_clears_only_matching_pointer(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        first_recording, first = self.new_version(owner, scope)
        second_recording, second = self.new_version(owner, scope)
        self.assertEqual(self.store.set_preferred_take(owner, scope, first), {"version_id": first})
        self.assertTrue(DeletionStore(self.api).request(owner, workspace, second_recording))
        self.assertEqual(self.store.get_preferred_take(owner, scope), {"version_id": first})
        self.assertIsNone(self.store.set_preferred_take(owner, scope, second))
        self.assertTrue(DeletionStore(self.api).request(owner, workspace, first_recording))
        self.assertEqual(self.store.get_preferred_take(owner, scope), {"version_id": None})
        self.assertIsNone(self.store.set_preferred_take(owner, scope, first))
        self.assertEqual(self.store.get_graph(owner, scope).versions, ())

    def test_concurrent_updates_leave_one_scoped_pointer(self):
        owner, workspace = self.workspace()
        editor = self.member(workspace, "editor")
        scope = self.scope(owner, workspace)
        _, first = self.new_version(owner, scope)
        _, second = self.new_version(owner, scope)
        barrier = Barrier(2)

        def set_choice(pair):
            barrier.wait(timeout=5)
            return self.store.set_preferred_take(pair[0], scope, pair[1])

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(set_choice, [(owner, first), (editor, second)]))
        self.assertEqual(outcomes, [{"version_id": first}, {"version_id": second}])
        self.assertIn(self.store.get_preferred_take(owner, scope)["version_id"], {first, second})
        with self.admin.begin() as conn:
            self.assertEqual(conn.execute(text(
                "SELECT count(*) FROM echograph.preferred_takes WHERE workspace_id=:w"
            ), {"w": workspace}).scalar_one(), 1)

    def test_runtime_direct_grants_and_repeatable_read_denied(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        _, version = self.new_version(owner, scope)
        params = {"p": owner, "w": workspace, "j": scope.project_id,
                  "i": scope.idea_id, "v": version}
        for statement in (
            "SELECT * FROM echograph.preferred_takes",
            "UPDATE echograph.preferred_takes SET version_id=:v",
            "INSERT INTO echograph.preferred_takes VALUES(:w,:j,:i,:v)",
            "DELETE FROM echograph.preferred_takes",
        ):
            with self.assertRaises(DBAPIError), self.api.begin() as conn:
                conn.execute(text(statement), params)
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(text(
                    "SELECT echograph.graph_set_preferred_take(:p,:w,:j,:i,:v)"
                ), params).scalar_one())
        self.assertEqual(self.store.get_preferred_take(owner, scope), {"version_id": None})


if __name__ == "__main__":
    unittest.main()
