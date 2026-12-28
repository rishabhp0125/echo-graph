"""Authenticated manual version graph HTTP contract, independent of deployment."""
import unittest
from uuid import UUID

from fastapi.testclient import TestClient

from echograph.api import RequestBudget, create_app
from echograph.version_graph import LinkState, VersionGraph, VersionLink, VersionNode, VersionScope


OWNER, VIEWER, OUTSIDER, WORKSPACE, OTHER, PROJECT, IDEA, REC1, REC2, VER1, VER2 = (
    UUID(int=i) for i in range(1, 12)
)
SCOPE = VersionScope(WORKSPACE, PROJECT, IDEA)
PROJECTS = f"/api/workspaces/{WORKSPACE}/projects"
IDEAS = PROJECTS + f"/{PROJECT}/ideas"
VERSIONS = IDEAS + f"/{IDEA}/versions"
LINKS = IDEAS + f"/{IDEA}/links"
TOKENS = {"owner": OWNER, "viewer": VIEWER, "outsider": OUTSIDER}


def header(who="owner"):
    return {"Authorization": "Bearer " + who}


class FakeGraphStore:
    def __init__(self):
        self.calls = []
        self.revoked = set()
        self.failure = False
        self.graph = VersionGraph(SCOPE)

    def authorize(self, method, actor, scope, *, edit=False):
        self.calls.append((method, actor, scope))
        if self.failure:
            raise RuntimeError("private database exception")
        return (actor in ({OWNER} if edit else {OWNER, VIEWER})
                and actor not in self.revoked
                and scope in {WORKSPACE, (WORKSPACE, PROJECT), SCOPE})

    def list_projects(self, actor, workspace):
        if self.authorize("projects", actor, workspace):
            return [{"id": PROJECT, "name": "Project", "created_by": OWNER}]

    def create_project(self, actor, workspace, name):
        if self.authorize("create_project", actor, workspace, edit=True):
            return PROJECT

    def list_ideas(self, actor, workspace, project):
        if self.authorize("ideas", actor, (workspace, project)):
            return [{"id": IDEA, "name": "Idea", "created_by": OWNER}]

    def create_idea(self, actor, workspace, project, name):
        if self.authorize("create_idea", actor, (workspace, project), edit=True):
            return IDEA

    def get_graph(self, actor, scope):
        if self.authorize("snapshot", actor, scope):
            return self.graph

    def add_version(self, actor, scope, recording):
        if not self.authorize("add_version", actor, scope, edit=True):
            return None
        key = {REC1: VER1, REC2: VER2}.get(recording)
        if key is None or any(v.version_id == key for v in self.graph.versions):
            return None
        self.graph = VersionGraph(scope, self.graph.versions + (
            VersionNode(scope, key, recording, actor),
        ), self.graph.links)
        return key

    def link_manually(self, actor, scope, parent, child):
        if not self.authorize("link_manually", actor, scope, edit=True):
            return False
        try:
            self.graph = VersionGraph(scope, self.graph.versions, self.graph.links + (
                VersionLink(scope, parent, child, LinkState.MANUAL, actor),
            ))
        except ValueError:
            return False
        return True


class GraphApiTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeGraphStore()
        self.client = TestClient(create_app(None, TOKENS.get, graph_store=self.store))

    def expect(self, method, path, code, who="owner", **kwargs):
        response = self.client.request(method, path, headers=header(who), **kwargs)
        self.assertEqual(response.status_code, code, response.text)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return response

    def test_opt_in_only(self):
        client = TestClient(create_app(None, TOKENS.get))
        self.assertEqual(client.get(PROJECTS, headers=header()).status_code, 404)

    def test_authentication_on_every_route(self):
        requests = [("GET", PROJECTS, None), ("POST", PROJECTS, {"name": "p"}),
                    ("GET", IDEAS, None), ("POST", IDEAS, {"name": "i"}),
                    ("GET", VERSIONS, None),
                    ("POST", VERSIONS, {"recording_id": str(REC1)}),
                    ("POST", LINKS, {"parent_id": str(VER1), "child_id": str(VER2)})]
        for method, path, body in requests:
            with self.subTest(method=method, path=path):
                kwargs = {"json": body} if body else {}
                for headers in [{}, header("invalid")]:
                    response = self.client.request(method, path, headers=headers, **kwargs)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.store.calls, [])

    def test_create_list_version_and_manual_link(self):
        self.assertEqual(self.expect("POST", PROJECTS, 201, json={"name": " Project "}).json(),
                         {"id": str(PROJECT), "name": "Project"})
        self.assertEqual(self.expect("GET", PROJECTS, 200, who="viewer").json(),
                         [{"id": str(PROJECT), "name": "Project"}])
        self.assertEqual(self.expect("POST", IDEAS, 201, json={"name": "Idea"}).json(),
                         {"id": str(IDEA), "name": "Idea"})
        self.assertEqual(self.expect("GET", IDEAS, 200, who="viewer").json(),
                         [{"id": str(IDEA), "name": "Idea"}])
        for recording, version in [(REC1, VER1), (REC2, VER2)]:
            self.assertEqual(self.expect("POST", VERSIONS, 201,
                                         json={"recording_id": str(recording)}).json(),
                             {"version_id": str(version), "recording_id": str(recording)})
        self.assertEqual(self.expect("POST", LINKS, 204,
                                     json={"parent_id": str(VER1), "child_id": str(VER2)}).content, b"")
        self.assertEqual(self.expect("GET", VERSIONS, 200, who="viewer").json(), {
            "versions": [{"version_id": str(VER1), "recording_id": str(REC1)},
                         {"version_id": str(VER2), "recording_id": str(REC2)}],
            "links": [{"parent_id": str(VER1), "child_id": str(VER2), "state": "manual"}],
        })
        self.assertIn(("snapshot", VIEWER, SCOPE), self.store.calls)

    def test_denied_missing_revoked_and_bad_edges_are_uniform(self):
        unavailable = {"detail": "Graph resource unavailable"}
        for method, path, body in [
            ("POST", PROJECTS, {"name": "p"}), ("POST", IDEAS, {"name": "i"}),
            ("POST", VERSIONS, {"recording_id": str(REC1)}),
            ("POST", LINKS, {"parent_id": str(VER1), "child_id": str(VER2)}),
        ]:
            self.assertEqual(self.expect(method, path, 404, who="viewer", json=body).json(),
                             unavailable)
        for path in [PROJECTS, IDEAS, VERSIONS]:
            self.assertEqual(self.expect("GET", path, 404, who="outsider").json(), unavailable)
            self.assertEqual(self.expect("GET", path.replace(str(WORKSPACE), str(OTHER)), 404).json(),
                             unavailable)
        self.assertEqual(self.expect("POST", VERSIONS, 404,
                                     json={"recording_id": str(OTHER)}).json(), unavailable)
        self.assertEqual(self.expect("POST", LINKS, 404,
                                     json={"parent_id": str(VER1), "child_id": str(VER1)}).json(),
                         unavailable)
        self.assertEqual(self.expect("GET", VERSIONS, 200, who="viewer").json(),
                         {"versions": [], "links": []})
        self.store.revoked.add(VIEWER)
        self.assertEqual(self.expect("GET", VERSIONS, 404, who="viewer").json(), unavailable)

    def test_request_validation_does_not_echo_input_or_call_store(self):
        invalid = {"detail": "Invalid request"}
        for path, payload in [
            (PROJECTS, {"name": "private", "principal_id": str(OWNER)}),
            (PROJECTS, {"name": "x" * 121}),
            (PROJECTS, {"name": " "}),
            (PROJECTS, {"name": "a\x00"}),
            (PROJECTS, {"name": 42}),
            (IDEAS, {"name": "private", "role": "owner"}),
            (VERSIONS, {"recording_id": "private"}),
            (VERSIONS, {"recording_id": str(REC1), "created_by": str(OWNER)}),
            (LINKS, {"parent_id": str(VER1), "child_id": str(VER2), "state": "suggested"}),
            (LINKS, {"parent_id": str(VER1), "child_id": str(VER2), "evidence_ref": str(OTHER)}),
        ]:
            self.assertEqual(self.expect("POST", path, 422, json=payload).json(), invalid)
        self.assertEqual(self.expect("GET", PROJECTS.replace(str(WORKSPACE), "private"), 422).json(),
                         invalid)
        self.assertEqual(self.expect("GET", VERSIONS + "?role=owner", 422).json(), invalid)
        self.assertEqual(self.expect("GET", PROJECTS, 422, content=b"private").json(), invalid)
        self.assertEqual(self.expect("POST", PROJECTS, 422, content=b"{private").json(), invalid)
        self.expect("POST", PROJECTS, 413, content=iter([b"x" * 2048, b"x" * 2049]))
        self.assertEqual(self.store.calls, [])

    def test_errors_and_nonmanual_graph_are_private(self):
        self.store.failure = True
        response = self.expect("GET", VERSIONS, 503)
        self.assertEqual(response.json(), {"detail": "Graph service unavailable"})
        self.store.failure = False
        self.store.graph = VersionGraph(SCOPE,
            (VersionNode(SCOPE, VER1, REC1, OWNER), VersionNode(SCOPE, VER2, REC2, OWNER)),
            (VersionLink(SCOPE, VER1, VER2, LinkState.SUGGESTED, OWNER, OTHER),))
        self.expect("GET", VERSIONS, 503)
        self.store.graph = VersionGraph(VersionScope(OTHER, PROJECT, IDEA))
        self.expect("GET", VERSIONS, 503)

    def test_allowed_origin_on_bounded_early_rejection(self):
        origin = "https://client.example"
        client = TestClient(create_app(None, TOKENS.get, graph_store=self.store,
                                      frontend_origin=origin))
        response = client.post(PROJECTS, headers={**header(), "Origin": origin},
                               content=b"x" * 4097)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], origin)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(self.store.calls, [])

    def test_shared_auth_budget(self):
        client = TestClient(create_app(None, TOKENS.get, graph_store=self.store,
                                      auth_budget=RequestBudget(1, 0)))
        self.assertEqual(client.get(PROJECTS, headers=header()).status_code, 200)
        self.assertEqual(client.get(IDEAS, headers=header()).status_code, 429)
        self.assertEqual(len(self.store.calls), 1)


if __name__ == "__main__":
    unittest.main()
