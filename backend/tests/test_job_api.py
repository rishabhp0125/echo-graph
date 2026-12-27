"""HTTP identity and response boundary tests; persistence tested separately."""
from datetime import datetime, timezone
import unittest
from uuid import UUID

from fastapi.testclient import TestClient

from echograph.api import create_app
from echograph.job_contract import JobAccessDenied

OWNER, VIEWER, OUTSIDER, SPACE, RECORDING, JOB = (UUID(int=i) for i in range(1, 7))
PATH = f"/api/workspaces/{SPACE}/recordings/{RECORDING}/analysis"


class FakeJobStore:
    def __init__(self):
        self.row = None
        self.calls = 0
        self.failure = False

    def enqueue(self, principal, workspace, recording):
        if self.failure:
            raise RuntimeError("internal private details")
        if (principal, workspace, recording) != (OWNER, SPACE, RECORDING):
            raise JobAccessDenied()
        self.calls += 1
        if self.row is None:
            now = datetime.now(timezone.utc)
            self.row = dict(id=JOB, workspace_id=SPACE, recording_id=RECORDING,
                            status="queued", attempts=0, failure_code=None,
                            created_at=now, updated_at=now, token="private lease")
        return self.row

    def get_status(self, principal, workspace, recording):
        if self.failure:
            raise RuntimeError("internal private details")
        if principal in (OWNER, VIEWER) and (workspace, recording) == (SPACE, RECORDING):
            return self.row
        return None


class JobApiTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeJobStore()
        self.identities = {"owner": OWNER, "viewer": VIEWER, "outside": OUTSIDER}
        self.client = TestClient(create_app(None, self.identities.get, recording_store=object(),
                                            recording_storage=object(), analysis_job_store=self.store))
        self.addCleanup(self.client.close)

    def test_authenticated_enqueue_and_status(self):
        self.assertEqual(self.client.get(PATH, headers=self.headers("owner")).status_code, 404)
        first = self.client.post(PATH, headers=self.headers("owner"))
        self.assertEqual(first.status_code, 202, first.text)
        self.assertEqual(first.json()["status"], "queued")
        self.assertEqual(first.json()["attempts"], 0)
        self.assertNotIn("token", first.json())
        self.assertEqual(first.headers["cache-control"], "no-store")
        second = self.client.post(PATH, headers=self.headers("owner"))
        self.assertEqual(second.json(), first.json())
        self.assertEqual(self.client.get(PATH, headers=self.headers("viewer")).json(), first.json())

    def test_denials_and_hidden_resource(self):
        self.assertEqual(self.client.post(PATH).status_code, 401)
        self.assertEqual(self.client.get(PATH).status_code, 401)
        for user in ("viewer", "outside"):
            self.assertEqual(self.client.post(PATH, headers=self.headers(user)).status_code, 404)
        self.client.post(PATH, headers=self.headers("owner"))
        self.assertEqual(self.client.get(PATH, headers=self.headers("outside")).status_code, 404)
        bad_path = PATH.replace(str(RECORDING), str(UUID(int=42)))
        self.assertEqual(self.client.post(bad_path, headers=self.headers("owner")).status_code, 404)
        self.assertEqual(self.client.get(bad_path, headers=self.headers("owner")).status_code, 404)
        self.assertEqual(self.store.calls, 1)

    def test_backend_failure_is_generic_and_no_store(self):
        self.store.failure = True
        for method in ("GET", "POST"):
            result = self.client.request(method, PATH, headers=self.headers("owner"))
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json(), {"detail": "Analysis service unavailable"})
            self.assertEqual(result.headers["cache-control"], "no-store")

    def test_not_enabled_by_default(self):
        with TestClient(create_app(None, self.identities.get)) as client:
            self.assertEqual(client.post(PATH, headers=self.headers("owner")).status_code, 404)
        with self.assertRaises(ValueError):
            create_app(None, self.identities.get, analysis_job_store=self.store)

    @staticmethod
    def headers(user):
        return {"Authorization": f"Bearer {user}"}
