"""Immutable revision boundary tests; all fixtures are synthetic metadata."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from unittest.mock import Mock
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from echograph.deletion_store import DeletionStore
from echograph.graph_store import GraphStore
from echograph.version_graph import GraphError, VersionScope

# Reuse the existing scoped PostgreSQL fixture methods without collecting
# the existing graph tests twice.
import test_graph_store as fixtures


class AnnotationContractTests(unittest.TestCase):
    def test_validation_and_exact_projection(self):
        store = GraphStore(None)
        store._write = Mock(return_value=True)
        principal, version = uuid4(), uuid4()
        scope = VersionScope(uuid4(), uuid4(), uuid4())
        for kwargs in ({"at_ms": True}, {"at_ms": -1}, {"at_ms": 300001},
                       {"at_ms": 1.0}, {"kind": "invalid"}, {"text": ""},
                       {"text": "x"*501}, {"text": "abc\0"}, {"text": "a\n"},
                       {"text": "a\u0085b"}, {"previous_id": "invalid"}):
            values = {"at_ms": 1000, "kind": "note", "text": "Name", "previous_id": None}
            values.update(kwargs)
            with self.assertRaises(GraphError):
                store.add_annotation(principal, scope, version, **values)
        store._write.assert_not_called()
        result = store.add_annotation(principal, scope, version, at_ms=1000,
                                      kind="note", text="  Name  ", previous_id=None)
        self.assertEqual(set(result), {"id", "previous_id", "at_ms", "kind", "text"})
        self.assertEqual(result["text"], "Name")
        store._read = Mock(return_value=[{**result, "id": str(result["id"]), "internal": "omit"}])
        self.assertEqual(store.list_annotations(principal, scope, version), [result])
        store._read.return_value = None
        self.assertIsNone(store.list_annotations(principal, scope, version))


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class AnnotationStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GraphStoreTests.setUpClass.__func__(cls)

    workspace = fixtures.GraphStoreTests.workspace
    member = fixtures.GraphStoreTests.member
    recording = fixtures.GraphStoreTests.recording
    scope = fixtures.GraphStoreTests.scope

    def version_fixture(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        recording = self.recording(owner, workspace)
        version = self.store.add_version(owner, scope, recording)
        self.assertIsNotNone(version)
        return owner, scope, recording, version

    def add(self, actor, scope, version, *, at_ms=500, kind="note", body="Revision", previous=None):
        return self.store.add_annotation(actor, scope, version, at_ms=at_ms,
                                         kind=kind, text=body, previous_id=previous)

    def test_read_write_roles_revisions_foreign_scope_and_erasure(self):
        owner, scope, recording, version = self.version_fixture()
        outsider, other_scope, _, other_version = self.version_fixture()
        viewer = self.member(scope.workspace_id, "viewer")
        editor = self.member(scope.workspace_id, "editor")
        contributor = self.member(scope.workspace_id, "contributor")
        inactive = self.member(scope.workspace_id, "owner", False)
        self.assertEqual(self.store.list_annotations(owner, scope, version), [])
        self.assertEqual(self.store.list_annotations(viewer, scope, version), [])
        self.assertEqual(self.store.list_annotations(contributor, scope, version), [])
        for denied in (outsider, inactive):
            self.assertIsNone(self.store.list_annotations(denied, scope, version))
        for denied in (outsider, inactive, viewer, contributor):
            self.assertIsNone(self.add(denied, scope, version))
        self.assertIsNone(self.add(owner, scope, other_version))
        self.assertIsNone(self.add(owner, other_scope, other_version))
        self.assertIsNone(self.store.list_annotations(outsider, other_scope, version))
        self.assertIsNone(self.add(owner, scope, version, at_ms=1001))
        first = self.add(editor, scope, version, at_ms=1000, body=" First ")
        self.assertEqual(first["at_ms"], 1000)
        self.assertEqual(first["text"], "First")
        self.assertIsNone(first["previous_id"])
        milestone = self.add(owner, scope, version, at_ms=0, kind="milestone")
        self.assertIsNotNone(milestone)
        self.assertIsNone(self.add(owner, scope, version, previous=milestone["id"]))
        self.assertIsNone(self.add(outsider, other_scope, other_version, previous=first["id"]))
        second = self.add(owner, scope, version, previous=first["id"], body="Updated")
        third = self.add(editor, scope, version, previous=second["id"], body="Updated further")
        self.assertIsNotNone(third)
        self.assertIsNone(self.add(owner, scope, version, previous=first["id"]))
        self.assertIsNone(self.add(owner, scope, version, previous=second["id"]))
        self.assertEqual(self.store.list_annotations(viewer, scope, version), [first, milestone, second, third])
        with self.admin.begin() as conn:
            self.assertEqual(conn.execute(text(
                "SELECT created_by FROM echograph.version_annotations WHERE id=:id"
            ), {"id": first["id"]}).scalar_one(), editor)
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE workspace_id=:w AND user_id IN (:viewer,:editor)"),
                         {"w": scope.workspace_id, "viewer": viewer, "editor": editor})
        self.assertIsNone(self.store.list_annotations(viewer, scope, version))
        self.assertIsNone(self.add(editor, scope, version, previous=third["id"]))
        self.assertTrue(DeletionStore(self.api).request(owner, scope.workspace_id, recording))
        self.assertIsNone(self.store.list_annotations(owner, scope, version))
        self.assertIsNone(self.add(owner, scope, version))
        with self.admin.begin() as conn:
            self.assertEqual(conn.execute(text(
                "SELECT count(*) FROM echograph.version_annotations WHERE workspace_id=:w"
            ), {"w": scope.workspace_id}).scalar_one(), 0)

    def test_version_scope_in_same_workspace(self):
        owner, scope, recording, version = self.version_fixture()
        other_idea = self.store.create_idea(owner, scope.workspace_id, scope.project_id, "Second")
        other_scope = VersionScope(scope.workspace_id, scope.project_id, other_idea)
        other_version = self.store.add_version(owner, other_scope, recording)
        self.assertIsNotNone(other_version)
        first = self.add(owner, scope, version)
        self.assertIsNone(self.add(owner, other_scope, other_version, previous=first["id"]))
        self.assertIsNone(self.store.list_annotations(owner, scope, other_version))
        self.assertEqual(self.store.list_annotations(owner, other_scope, other_version), [])

    def test_concurrent_revisions_cannot_fork(self):
        owner, scope, _, version = self.version_fixture()
        editor = self.member(scope.workspace_id, "editor")
        first = self.add(owner, scope, version)
        barrier = Barrier(2)
        def append(actor):
            barrier.wait(timeout=5)
            return self.add(actor, scope, version, previous=first["id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(append, [owner, editor]))
        self.assertEqual(sum(outcome is not None for outcome in outcomes), 1)
        self.assertEqual(len(self.store.list_annotations(owner, scope, version)), 2)

    def test_version_cap_and_runtime_grants(self):
        owner, scope, _, version = self.version_fixture()
        first = self.add(owner, scope, version)
        for _ in range(63):
            self.assertIsNotNone(self.add(owner, scope, version))
        self.assertIsNone(self.add(owner, scope, version))
        self.assertIsNone(self.add(owner, scope, version, previous=first["id"]))
        self.assertEqual(len(self.store.list_annotations(owner, scope, version)), 64)
        for statement in (
            "SELECT * FROM echograph.version_annotations",
            "UPDATE echograph.version_annotations SET body='mutated'",
            "DELETE FROM echograph.version_annotations",
        ):
            with self.assertRaises(DBAPIError), self.api.begin() as conn:
                conn.execute(text(statement))

    def test_workspace_cap(self):
        owner, scope, recording, version = self.version_fixture()
        for i in range(8):
            if i != 0:
                idea = self.store.create_idea(owner, scope.workspace_id, scope.project_id, f"Idea {i}")
                scoped = VersionScope(scope.workspace_id, scope.project_id, idea)
                version = self.store.add_version(owner, scoped, recording)
            else:
                scoped = scope
            for _ in range(64):
                self.assertIsNotNone(self.add(owner, scoped, version))
        idea = self.store.create_idea(owner, scope.workspace_id, scope.project_id, "Ninth")
        scoped = VersionScope(scope.workspace_id, scope.project_id, idea)
        version = self.store.add_version(owner, scoped, recording)
        self.assertIsNone(self.add(owner, scoped, version))
        self.assertEqual(self.store.list_annotations(owner, scoped, version), [])

    def test_raw_sql_input_checks(self):
        owner, scope, _, version = self.version_fixture()
        params = {"p": owner, "w": scope.workspace_id, "j": scope.project_id,
                  "i": scope.idea_id, "v": version, "k": uuid4()}
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(text(
                    "SELECT echograph.graph_add_annotation(:p,:w,:j,:i,:v,:k,NULL,0,'note','New')"
                ), params).scalar_one())

        for at, kind, body in ((1001, "note", "After end"), (1, "bad", "Invalid"),
                               (0, "note", " "), (1, "note", "Bad\n"), (1, "note", "\u00a0"),
                               (0, "note", "Bad\u0085"), (0, "note", "x"*501)):
            with self.api.begin() as conn:
                self.assertFalse(conn.execute(text(
                    "SELECT echograph.graph_add_annotation(:p,:w,:j,:i,:v,:k,NULL,:t,:kind,:body)"
                ), {"p": owner, "w": scope.workspace_id, "j": scope.project_id,
                    "i": scope.idea_id, "v": version, "k": uuid4(), "t": at,
                    "kind": kind, "body": body}).scalar_one())
        self.assertEqual(self.store.list_annotations(owner, scope, version), [])


if __name__ == "__main__":
    unittest.main()
