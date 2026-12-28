"""Disposable PostgreSQL tests for transactional project/idea/graph storage.

All IDs and labels are synthetic test metadata, no audio or provider calls.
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

from echograph.deletion_store import DeletionStore
from echograph.graph_store import GraphStore
from echograph.version_graph import GraphError, LinkState, VersionScope
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class GraphStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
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
        cls.store = GraphStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(owner, "Graph test workspace")["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.pending_recording_deletions WHERE workspace_id=:w"),
                             {"w": workspace})
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"),
                             {"w": workspace})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"),
                             {"w": workspace})
        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role, active=True):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role,active)
                VALUES (:w,:p,:r,:a)"""), {"w": workspace, "p": principal, "r": role, "a": active})
        return principal

    def recording(self, owner, workspace):
        key, recording = uuid4(), uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.recordings(id,workspace_id,uploader_id,object_key,
                filename,title,content_type,rights_attested,size_bytes,sha256_hex,duration_seconds,
                sample_rate,channels,codec,format)
                VALUES(:r,:w,:p,:k,'test.wav','Metadata only','audio/wav',true,44,:h,1,8000,1,'pcm_s16le','wav')"""),
                {"r": recording, "w": workspace, "p": owner, "k": key,
                 "h": sha256(recording.bytes).hexdigest()})
        return recording

    def scope(self, owner, workspace):
        project = self.store.create_project(owner, workspace, "  Project  ")
        self.assertIsNotNone(project)
        idea = self.store.create_idea(owner, workspace, project, "Idea")
        self.assertIsNotNone(idea)
        return VersionScope(workspace, project, idea)

    def test_authorized_hierarchy_and_roles_revocation(self):
        owner, workspace = self.workspace()
        stranger, other_workspace = self.workspace()
        viewer = self.member(workspace, "viewer")
        contributor = self.member(workspace, "contributor")
        editor = self.member(workspace, "editor")
        inactive = self.member(workspace, "owner", False)
        scope = self.scope(owner, workspace)
        self.assertEqual(self.store.list_projects(viewer, workspace), [{"id": scope.project_id, "name": "Project"}])
        self.assertEqual(self.store.list_ideas(contributor, workspace, scope.project_id),
                         [{"id": scope.idea_id, "name": "Idea"}])
        self.assertEqual(self.store.get_graph(viewer, scope).versions, ())
        for denied in (stranger, inactive):
            self.assertIsNone(self.store.list_projects(denied, workspace))
            self.assertIsNone(self.store.list_ideas(denied, workspace, scope.project_id))
            self.assertIsNone(self.store.get_graph(denied, scope))
        recording = self.recording(owner, workspace)
        for denied in (stranger, inactive, viewer, contributor):
            self.assertIsNone(self.store.create_project(denied, workspace, "Denied"))
            self.assertIsNone(self.store.create_idea(denied, workspace, scope.project_id, "Denied"))
            self.assertIsNone(self.store.add_version(denied, scope, recording))
        self.assertIsNone(self.store.create_idea(stranger, other_workspace, scope.project_id, "Cross scope"))
        node = self.store.add_version(editor, scope, recording)
        self.assertIsNotNone(node)
        self.assertEqual(self.store.get_graph(viewer, scope).versions[0].created_by, editor)
        with self.admin.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE user_id=:p AND workspace_id=:w"),
                         {"p": viewer, "w": workspace})
        self.assertIsNone(self.store.get_graph(viewer, scope))
        self.assertIsNone(self.store.list_projects(viewer, workspace))

    def test_manual_links_branching_scope_duplicates_cycles_and_deletion(self):
        owner, workspace = self.workspace()
        outsider, other_workspace = self.workspace()
        scope = self.scope(owner, workspace)
        idea2 = self.store.create_idea(owner, workspace, scope.project_id, "Idea 2")
        scope2 = VersionScope(workspace, scope.project_id, idea2)
        recordings = [self.recording(owner, workspace) for _ in range(3)]
        a, b, c = [self.store.add_version(owner, scope, r) for r in recordings]
        d = self.store.add_version(owner, scope2, recordings[2])
        self.assertIsNone(self.store.add_version(owner, scope, recordings[0]))
        self.assertIsNone(self.store.add_version(owner, scope, self.recording(outsider, other_workspace)))
        self.assertFalse(self.store.link_manually(owner, scope, a, a))
        self.assertFalse(self.store.link_manually(owner, scope, a, d))
        self.assertTrue(self.store.link_manually(owner, scope, a, b))
        self.assertTrue(self.store.link_manually(owner, scope, a, c))
        self.assertTrue(self.store.link_manually(owner, scope, b, c))
        self.assertFalse(self.store.link_manually(owner, scope, c, a))
        self.assertFalse(self.store.link_manually(owner, scope, a, b))
        self.assertFalse(self.store.link_manually(outsider, scope, c, b))
        graph = self.store.get_graph(owner, scope)
        self.assertEqual({(l.parent_id,l.child_id,l.state) for l in graph.links},
                         {(a,b,LinkState.MANUAL),(a,c,LinkState.MANUAL),(b,c,LinkState.MANUAL)})
        self.assertTrue(DeletionStore(self.api).request(owner, workspace, recordings[2]))
        graph = self.store.get_graph(owner, scope)
        self.assertEqual({v.version_id for v in graph.versions}, {a,b})
        self.assertEqual([(l.parent_id,l.child_id) for l in graph.links], [(a,b)])
        self.assertEqual(self.store.get_graph(owner, scope2).versions, ())
        self.assertIsNone(self.store.add_version(owner, scope, recordings[2]))

    def test_concurrent_opposing_links_cannot_create_cycle(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        a, b = [self.store.add_version(owner, scope, self.recording(owner, workspace)) for _ in range(2)]
        barrier = Barrier(2)

        def link(pair):
            barrier.wait(timeout=5)
            return self.store.link_manually(owner, scope, *pair)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(link, [(a,b),(b,a)]))
        self.assertEqual(sorted(outcomes), [False,True])
        self.assertEqual(len(self.store.get_graph(owner,scope).links), 1)

    def test_runtime_cannot_bypass_write_boundary_or_use_stale_snapshot(self):
        owner, workspace = self.workspace()
        scope = self.scope(owner, workspace)
        for statement in (
            "SELECT * FROM echograph.version_nodes",
            "SELECT * FROM echograph.manual_version_links",
            "DELETE FROM echograph.musical_projects",
            "SELECT echograph.graph_write_lock(:p,:w)",
        ):
            with self.assertRaises(DBAPIError), self.api.begin() as conn:
                conn.execute(text(statement), {"p": owner, "w": workspace})
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(text("SELECT echograph.graph_create_idea(:p,:w,:j,:i,'Stale')"),
                    {"p": owner, "w": workspace, "j": scope.project_id, "i": uuid4()}).scalar_one())

    def test_project_quota_and_validation(self):
        owner, workspace = self.workspace()
        for index in range(32):
            self.assertIsNotNone(self.store.create_project(owner, workspace, f"Project {index}"))
        self.assertIsNone(self.store.create_project(owner, workspace, "Past cap"))
        self.assertEqual(len(self.store.list_projects(owner, workspace)), 32)
        for name in ("", " ", "x"*121, "\x00"):
            with self.assertRaises(GraphError):
                self.store.create_project(owner, workspace, name)
        with self.assertRaises(GraphError):
            self.store.list_projects("not uuid", workspace)


if __name__ == "__main__":
    unittest.main()
