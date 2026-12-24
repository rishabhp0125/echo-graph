"""HTTP boundary tests using controlled identity and persistence dependencies."""
import unittest
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from echograph.api import SupabaseAuthVerifier, create_app


ALICE = UUID(int=101)
BOB = UUID(int=102)
ALICE_SPACE = UUID(int=201)
BOB_SPACE = UUID(int=202)
REVOKED_SPACE = UUID(int=203)


class FakeStore:
    def __init__(self):
        self.rows = {
            ALICE_SPACE: (ALICE, "Alice space"),
            BOB_SPACE: (BOB, "Bob space"),
        }
        self.calls = []

    def create_workspace(self, principal_id, name):
        self.calls.append(("create", principal_id, name))
        return {"id": ALICE_SPACE, "name": name}

    def list_workspaces(self, principal_id):
        self.calls.append(("list", principal_id))
        return [
            {"id": workspace_id, "name": name}
            for workspace_id, (owner, name) in self.rows.items()
            if owner == principal_id
        ]

    def get_workspace(self, principal_id, workspace_id):
        self.calls.append(("get", principal_id, workspace_id))
        row = self.rows.get(workspace_id)
        if row is None or row[0] != principal_id:
            return None
        return {"id": workspace_id, "name": row[1]}


def auth(token):
    return {"alice-test": ALICE, "bob-test": BOB, "fake-type": str(ALICE)}.get(token)


class WorkspaceAPITests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.client = TestClient(create_app(self.store, auth))
        self.alice = {"Authorization": "Bearer alice-test"}
        self.bob = {"Authorization": "Bearer bob-test"}

    def tearDown(self):
        self.client.close()

    def test_health_public_liveness_only(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(self.store.calls, [])

    def test_protected_routes_require_verified_identity(self):
        headers_to_test = (
            {},
            {"Authorization": "Basic alice-test"},
            {"Authorization": "Bearer unknown"},
            {"Authorization": "Bearer fake-type"},
            {"Authorization": "Bearer alice-test bad"},
            {"Authorization": "Bearer " + "a" * 8193},
        )
        for headers in headers_to_test:
            with self.subTest(headers=bool(headers)):
                for path in ("/api/workspaces", f"/api/workspaces/{ALICE_SPACE}"):
                    response = self.client.get(path, headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
                response = self.client.post(
                    "/api/workspaces", headers=headers, json={"name": "Workspace"}
                )
                self.assertEqual(response.status_code, 401)
        self.assertEqual(self.store.calls, [])

    def test_create_validates_and_binds_authenticated_principal(self):
        response = self.client.post(
            "/api/workspaces", headers=self.alice, json={"name": "  new space  "}
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            response.json(), {"id": str(ALICE_SPACE), "name": "new space"}
        )
        self.assertEqual(self.store.calls, [("create", ALICE, "new space")])

    def test_create_rejects_client_identity_roles_and_invalid_names(self):
        for payload in (
            {"name": "new", "role": "owner"},
            {"name": "new", "user_id": str(BOB)},
            {"name": "new", "id": str(BOB_SPACE)},
            {"name": "new", "workspace_id": str(BOB_SPACE)},
            {"name": " "},
            {"name": "bad\x00name"},
            {"name": "a" * 121},
            {"name": 42},
            {},
        ):
            with self.subTest(payload=payload):
                response = self.client.post(
                    "/api/workspaces", headers=self.alice, json=payload
                )
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json(), {"detail": "Invalid request"})
        self.assertEqual(self.store.calls, [])

    def test_list_uses_authenticated_user_not_query_or_headers(self):
        response = self.client.get(
            f"/api/workspaces?user_id={BOB}",
            headers={**self.alice, "X-User-Id": str(BOB), "X-Role": "owner"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [{"id": str(ALICE_SPACE), "name": "Alice space"}])
        self.assertEqual(self.store.calls, [("list", ALICE)])

    def test_get_isolation_and_non_disclosure(self):
        response = self.client.get(
            f"/api/workspaces/{ALICE_SPACE}", headers=self.alice
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"id": str(ALICE_SPACE), "name": "Alice space"})
        denied = self.client.get(
            f"/api/workspaces/{ALICE_SPACE}", headers=self.bob
        )
        missing = self.client.get(
            f"/api/workspaces/{REVOKED_SPACE}", headers=self.bob
        )
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(denied.json(), missing.json())
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(
            self.store.calls[-2:],
            [("get", BOB, ALICE_SPACE), ("get", BOB, REVOKED_SPACE)],
        )

    def test_malformed_workspace_id_rejected(self):
        response = self.client.get("/api/workspaces/not-a-uuid", headers=self.alice)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.store.calls, [])


class SupabaseAuthVerifierTests(unittest.TestCase):
    def verifier(self, handler):
        return SupabaseAuthVerifier(
            "https://example.test", "test-anon-key",
            transport=httpx.MockTransport(handler),
        )

    def test_verified_identity_from_remote_provider(self):
        def handle(request):
            self.assertEqual(str(request.url), "https://example.test/auth/v1/user")
            self.assertEqual(request.headers["authorization"], "Bearer test-access-token")
            self.assertEqual(request.headers["apikey"], "test-anon-key")
            return httpx.Response(200, json={"id": str(ALICE)})

        self.assertEqual(self.verifier(handle)("test-access-token"), ALICE)

    def test_provider_errors_invalid_responses_and_redirect_denied(self):
        responses = (
            httpx.Response(401),
            httpx.Response(500),
            httpx.Response(302, headers={"location": "https://different.test"}),
            httpx.Response(200, json={"id": "not-a-uuid"}),
            httpx.Response(200, json={"id": 101}),
            httpx.Response(200, json=[]),
            httpx.Response(200, content=b"not json"),
        )
        for response in responses:
            with self.subTest(status=response.status_code):
                self.assertIsNone(self.verifier(lambda _: response)("test-token"))

    def test_timeout_and_invalid_token_deny(self):
        def timeout(_):
            raise httpx.ReadTimeout("test-timeout")

        self.assertIsNone(self.verifier(timeout)("test-token"))
        verifier = self.verifier(lambda _: self.fail("Malformed token reached provider"))
        self.assertIsNone(verifier("invalid token"))
        self.assertIsNone(verifier(""))

    def test_invalid_configuration_fails_closed(self):
        for url, key in (
            ("http://example.test", "test-key"),
            ("https://user:password@example.test", "test-key"),
            ("https://example.test/redirect", "test-key"),
            ("https://example.test?token=hidden", "test-key"),
            ("https://example.test", ""),
            ("https://example.test", "line\nbreak"),
        ):
            with self.subTest(url_scheme=url[:5]):
                with self.assertRaisesRegex(ValueError, "^Invalid Supabase authentication configuration$"):
                    SupabaseAuthVerifier(url, key)


if __name__ == "__main__":
    unittest.main()
