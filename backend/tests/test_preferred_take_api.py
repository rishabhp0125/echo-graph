"""Authenticated idea-scoped preferred selection contract (no live provider)."""
import unittest

from fastapi.testclient import TestClient

from echograph.api import create_app
from test_graph_api import FakeGraphStore, TOKENS, IDEA, OTHER, VIEWER, VER1, VER2, IDEAS, header

PATH = IDEAS + f"/{IDEA}/preferred-take"


class PreferredStore(FakeGraphStore):
    def __init__(self):
        super().__init__()
        self.selected = None

    def get_preferred_take(self, actor, scope):
        if self.authorize("preferred", actor, scope):
            return {"version_id": self.selected, "internal_actor": actor}

    def set_preferred_take(self, actor, scope, version_id):
        if not self.authorize("set_preferred", actor, scope, edit=True):
            return None
        if version_id not in (None, VER1, VER2):
            return None
        self.selected = version_id
        return {"version_id": version_id, "internal_actor": actor}


class PreferredTakeApiTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferredStore()
        self.client = TestClient(create_app(None, TOKENS.get, graph_store=self.store))
        self.addCleanup(self.client.close)

    def check(self, method, status=200, path=PATH, who="owner", **kwargs):
        res = self.client.request(method, path, headers=header(who), **kwargs)
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual(res.headers.get("Cache-Control"), "no-store")
        return res.json()

    def test_set_replace_clear_idempotent_and_projection(self):
        self.assertEqual(self.check("GET"), {"version_id": None})
        for version in (VER1, VER1, VER2, None, None):
            body = {"version_id": str(version) if version is not None else None}
            self.assertEqual(self.check("POST", json=body), body)
            self.assertEqual(self.check("GET", who="viewer"), body)
        self.assertEqual(self.store.graph.versions, ())
        self.assertEqual(self.store.graph.links, ())

    def test_auth_roles_revoked_and_exact_scope(self):
        for method, kwargs in [("GET", {}), ("POST", {"json": {"version_id": str(VER1)}})]:
            self.assertEqual(self.client.request(method, PATH, **kwargs).status_code, 401)
            self.check(method, 404, who="outsider", **kwargs)
            self.check(method, 404, path=PATH.replace(str(IDEA), str(OTHER)), **kwargs)
        self.check("POST", 404, who="viewer", json={"version_id": None})
        self.check("POST", 404, json={"version_id": str(OTHER)})
        self.store.revoked.add(VIEWER)
        self.check("GET", 404, who="viewer")
        self.assertIsNone(self.store.selected)

    def test_malformed_requests_do_not_reach_store(self):
        for body in ({}, {"version_id": 5}, {"version_id": False}, {"version_id": "bad"},
                     {"version_id": None, "role": "owner"}):
            self.check("POST", 422, json=body)
        self.check("GET", 422, path=PATH+"?role=owner")
        self.check("POST", 413, content=b"x"*4097)
        self.assertEqual(self.store.calls, [])

    def test_bad_store_responses_fail_closed(self):
        for value in ({}, {"version_id": "not-a-uuid"}, {"version_id": 3}, []):
            self.store.get_preferred_take = lambda *args: value
            self.assertEqual(self.check("GET", 503), {"detail": "Graph service unavailable"})
        self.store.set_preferred_take = lambda *args: {"version_id": VER2}
        self.check("POST", 503, json={"version_id": str(VER1)})
        self.store.set_preferred_take = lambda *args: None
        self.check("POST", 404, json={"version_id": None})

    def test_opt_in(self):
        with TestClient(create_app(None, TOKENS.get)) as client:
            self.assertEqual(client.get(PATH, headers=header()).status_code, 404)


if __name__ == "__main__":
    unittest.main()
