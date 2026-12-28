"""Local owner erasure HTTP boundary, with no real service or user data."""
import unittest
from unittest.mock import Mock
from uuid import UUID

from fastapi.testclient import TestClient

from echograph.api import create_app

A, B, W, R = (UUID(int=i) for i in range(1, 5))
PATH = f"/api/workspaces/{W}/recordings/{R}"
ORIGIN = "http://localhost:5173"
AUTH = {"Authorization": "Bearer alice"}


class DeletionApiTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.request.side_effect = lambda user, workspace, recording: (
            user == A and workspace == W and recording == R
        )
        self.client = TestClient(create_app(
            None, {"alice": A, "bob": B}.get, frontend_origin=ORIGIN,
            recording_store=Mock(), recording_storage=Mock(), deletion_store=self.store,
        ))
        self.addCleanup(self.client.close)

    def test_owner_requests_not_claims_physical_completion(self):
        r = self.client.delete(PATH, headers=AUTH)
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json(), {"status": "erasure_requested"})
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.store.request.assert_called_once_with(A, W, R)

    def test_missing_denied_and_repeated_requests_are_indistinguishable(self):
        denied = (
            self.client.delete(PATH, headers={"Authorization": "Bearer bob"}),
            self.client.delete(PATH.replace(str(W), str(B)), headers=AUTH),
            self.client.delete(PATH.replace(str(R), str(B)), headers=AUTH),
        )
        self.store.request.side_effect = None
        self.store.request.return_value = False
        repeated = self.client.delete(PATH, headers=AUTH)
        for r in (*denied, repeated):
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json(), {"detail": "Recording not found"})

    def test_missing_identity_and_malformed_uuid_not_forwarded(self):
        self.assertEqual(self.client.delete(PATH).status_code, 401)
        malformed = self.client.delete(PATH.replace(str(R), "private-invalid"), headers=AUTH)
        self.assertEqual(malformed.status_code, 422)
        self.assertEqual(malformed.json(), {"detail": "Invalid request"})
        self.store.request.assert_not_called()

    def test_failure_has_no_key_path_or_details(self):
        self.store.request.side_effect = RuntimeError("private object key and path")
        r = self.client.delete(PATH, headers=AUTH)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json(), {"detail": "Recording deletion unavailable"})
        self.assertEqual(r.headers["Cache-Control"], "no-store")

    def test_opt_in_cors(self):
        preflight = {"Origin": ORIGIN, "Access-Control-Request-Method": "DELETE",
                     "Access-Control-Request-Headers": "Authorization"}
        self.assertEqual(self.client.options(PATH, headers=preflight).status_code, 200)
        with TestClient(create_app(None, {"alice": A}.get, frontend_origin=ORIGIN)) as default:
            self.assertEqual(default.delete(PATH, headers=AUTH).status_code, 404)
            self.assertEqual(default.options(PATH, headers=preflight).status_code, 400)
        with self.assertRaises(ValueError):
            create_app(None, {"alice": A}.get, deletion_store=self.store)
