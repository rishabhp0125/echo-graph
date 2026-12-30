import unittest
from uuid import UUID
from fastapi.testclient import TestClient
from echograph.api import create_app
from test_workspace_api import FakeStore, auth, ALICE, BOB, ALICE_SPACE

PATH = f"/api/workspaces/{ALICE_SPACE}/members"
HEADERS = {"Authorization": "Bearer alice-test"}
OTHER = {"Authorization": "Bearer bob-test"}


class MemberStore(FakeStore):
    def __init__(self):
        super().__init__()
        self.active = True

    def list_members(self, principal, workspace):
        if (principal, workspace) != (ALICE, ALICE_SPACE):
            return None
        return [{"user_id": ALICE, "role": "owner", "active": True, "secret": "not returned"},
                {"user_id": BOB, "role": "viewer", "active": self.active}]

    def revoke_member(self, principal, workspace, user):
        if (principal, workspace, user) != (ALICE, ALICE_SPACE, BOB):
            return False
        self.active = False
        return True


class MembershipApiTests(unittest.TestCase):
    def setUp(self):
        self.store = MemberStore()
        self.client = TestClient(create_app(self.store, auth, membership_management=True))
        self.addCleanup(self.client.close)

    def test_list_and_revoke_idempotently(self):
        r = self.client.get(PATH, headers=HEADERS)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(r.json()[0], {"user_id": str(ALICE), "role": "owner", "active": True})
        for _ in range(2):
            r = self.client.post(f"{PATH}/{BOB}/revoke", headers=HEADERS)
            self.assertEqual((r.status_code, r.content), (204, b""))
        self.assertFalse(self.client.get(PATH, headers=HEADERS).json()[1]["active"])

    def test_denial_without_disclosure(self):
        for method, path in (("GET", PATH), ("POST", f"{PATH}/{BOB}/revoke")):
            self.assertEqual(self.client.request(method, path).status_code, 401)
            self.assertEqual(self.client.request(method, path, headers=OTHER).status_code, 404)
        self.assertEqual(self.client.post(f"{PATH}/{ALICE}/revoke", headers=HEADERS).status_code, 404)
        self.assertEqual(self.client.post(f"{PATH}/{UUID(int=999)}/revoke", headers=HEADERS).status_code, 404)
        self.assertTrue(self.store.active)

    def test_body_and_query_are_rejected(self):
        for path in (PATH, f"{PATH}/{BOB}/revoke"):
            for method in ("GET", "POST"):
                self.assertEqual(self.client.request(method, path + "?role=owner", headers=HEADERS).status_code, 422)
                self.assertEqual(self.client.request(method, path, headers=HEADERS, json={"role": "owner"}).status_code, 422)
        self.assertTrue(self.store.active)

    def test_malformed_store_fails_closed(self):
        for rows in ([{"user_id": BOB, "role": "viewer", "active": True}], [], [{"user_id": ALICE,"role":"owner","active":"yes"}]):
            self.store.list_members = lambda *_: rows
            self.assertEqual(self.client.get(PATH, headers=HEADERS).status_code, 503)

    def test_not_enabled_by_default(self):
        with TestClient(create_app(self.store, auth)) as app:
            self.assertEqual(app.get(PATH, headers=HEADERS).status_code, 404)
            self.assertEqual(app.post(f"{PATH}/{BOB}/revoke", headers=HEADERS).status_code, 404)
