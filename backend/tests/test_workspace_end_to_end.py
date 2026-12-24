"""HTTP + actual PostgreSQL integration using test-only verified identities."""
import os
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from echograph.api import create_app
from echograph.workspace_store import WorkspaceStore


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class WorkspaceEndToEndTests(unittest.TestCase):
    def test_authenticated_create_list_read_cross_tenant_and_revocation(self):
        url = make_url(os.environ["TEST_DATABASE_URL"])
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            self.fail("Integration requires disposable echograph_test")
        engine = create_engine(url, hide_parameters=True)
        self.addCleanup(engine.dispose)
        alice, bob = uuid4(), uuid4()
        client = TestClient(create_app(WorkspaceStore(engine), {"alice": alice, "bob": bob}.get))
        self.addCleanup(client.close)
        a = {"Authorization": "Bearer alice"}
        b = {"Authorization": "Bearer bob"}
        result = client.post("/api/workspaces", headers=a, json={"name": "Test workspace"})
        self.assertEqual(result.status_code, 201)
        workspace = result.json()
        path = "/api/workspaces/" + workspace["id"]
        self.assertEqual(client.get("/api/workspaces", headers=a).json(), [workspace])
        self.assertEqual(client.get(path, headers=a).json(), workspace)
        self.assertEqual(client.get("/api/workspaces", headers=b).json(), [])
        self.assertEqual(client.get(path, headers=b).status_code, 404)
        with engine.begin() as conn:
            conn.execute(text("UPDATE echograph.workspace_memberships SET active=false WHERE user_id=:user"), {"user": alice})
        self.assertEqual(client.get(path, headers=a).status_code, 404)
        self.assertEqual(client.get("/api/workspaces", headers=a).json(), [])


if __name__ == "__main__":
    unittest.main()
