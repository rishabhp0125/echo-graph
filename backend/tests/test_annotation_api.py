"""HTTP annotation contract and fail-closed response projection."""
import unittest
from uuid import UUID

from fastapi.testclient import TestClient

from echograph.api import create_app
from test_graph_api import FakeGraphStore, TOKENS, SCOPE, OWNER, VIEWER, OTHER, VER1, VERSIONS, header


PATH = VERSIONS + f"/{VER1}/annotations"
BODY = {"previous_id": None, "at_ms": 1200, "kind": "note", "text": "Test note"}


class AnnotationStore(FakeGraphStore):
    def __init__(self):
        super().__init__()
        self.annotations = []

    def list_annotations(self, actor, scope, version):
        if self.authorize("annotations", actor, scope) and version == VER1:
            return self.annotations

    def add_annotation(self, actor, scope, version, **values):
        if not self.authorize("annotation", actor, scope, edit=True) or version != VER1:
            return None
        prev = values["previous_id"]
        if prev is not None and (not any(row["id"] == prev and row["kind"] == values["kind"]
                                        for row in self.annotations)
                                 or any(row["previous_id"] == prev for row in self.annotations)):
            return None
        row = {"id": UUID(int=100 + len(self.annotations)), **values, "created_by": actor}
        self.annotations.append(row)
        return row


class AnnotationApiTests(unittest.TestCase):
    def setUp(self):
        self.store = AnnotationStore()
        self.client = TestClient(create_app(None, TOKENS.get, graph_store=self.store))
        self.addCleanup(self.client.close)

    def request(self, method, path=PATH, who="owner", status=200, **kwargs):
        response = self.client.request(method, path, headers=header(who), **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        return response.json()

    def test_create_revision_read_history_without_actor(self):
        first = self.request("POST", status=201, json={**BODY, "text": " Test note "})
        self.assertEqual(first, {"id": str(UUID(int=100)), **BODY})
        second = self.request("POST", status=201, json={**BODY, "previous_id": first["id"],
                                                        "at_ms": 1500, "text": "Revised note"})
        self.assertEqual(self.request("GET", who="viewer"), [first, second])
        self.request("POST", status=404, json={**BODY, "previous_id": first["id"]})
        self.assertEqual(self.request("GET"), [first, second])

    def test_current_grants_and_scope(self):
        for method, payload in [("GET", {}), ("POST", {"json": BODY})]:
            self.assertEqual(self.client.request(method, PATH, **payload).status_code, 401)
            self.request(method, who="outsider", status=404, **payload)
            self.request(method, path=PATH.replace(str(VER1), str(OTHER)), status=404, **payload)
        self.request("POST", who="viewer", status=404, json=BODY)
        self.store.revoked.add(VIEWER)
        self.request("GET", who="viewer", status=404)

    def test_bad_inputs_never_reach_store(self):
        for change in ({"at_ms": True}, {"at_ms": 1.2}, {"at_ms": "1"}, {"at_ms": -1},
                       {"at_ms": 300001}, {"text": "x"*501}, {"text": "  "},
                       {"text": "a\n"}, {"text": "x\x85"}, {"kind": "preferred"},
                       {"previous_id": "bad"}, {"created_by": str(OWNER)}):
            self.request("POST", status=422, json={**BODY, **change})
        self.request("POST", status=422, json={k:v for k,v in BODY.items() if k != "previous_id"})
        self.request("GET", path=PATH + "?role=owner", status=422)
        self.request("POST", status=413, content=b"x"*4097)
        self.assertEqual(self.store.calls, [])

    def test_malformed_store_history_fails_closed(self):
        first = {"id": UUID(int=100), **BODY}
        child = {"id": UUID(int=101), **BODY, "previous_id": first["id"]}
        for rows in ([child], [first, first], [first, child, {**child, "id": UUID(int=102)}],
                     [first, {**child, "kind": "milestone"}], [{**first, "text": " private\x00"}],
                     [first]*65):
            self.store.annotations = rows
            self.assertEqual(self.request("GET", status=503), {"detail": "Graph service unavailable"})
        self.store.failure = True
        self.request("GET", status=503)

    def test_post_response_must_match_requested_values(self):
        self.store.add_annotation = lambda *args, **kw: {"id": UUID(int=100), **BODY, "at_ms": 5}
        self.request("POST", status=503, json=BODY)

    def test_route_opt_in(self):
        with TestClient(create_app(None, TOKENS.get)) as client:
            self.assertEqual(client.get(PATH, headers=header()).status_code, 404)


if __name__ == "__main__":
    unittest.main()
