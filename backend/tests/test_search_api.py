"""Opt-in HTTP retrieval route tests with nonmusical calibration data."""
from dataclasses import asdict
import json
import unittest
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from echograph.api import RequestBudget, create_app
from echograph.audio_features import _extract_pcm
from echograph.pitch_analysis import analyze_pitch_pcm


OWNER, VIEWER, OUTSIDER, SPACE, SOURCE, CANDIDATE, HIDDEN, OTHER_SPACE = (
    UUID(int=i) for i in range(1, 9)
)
BASE = f"/api/workspaces/{SPACE}/recordings/{SOURCE}"
SEARCH = BASE + "/similar"
INDEX = BASE + "/retrieval-index"


def result(amplitude):
    # Constant nonmusical calibration samples only.
    raw = amplitude.to_bytes(2, "little", signed=True) * 8000
    return {
        "job_id": uuid4(), "schema_version": "analysis-result-v1",
        "payload": json.loads(json.dumps({
            "acoustic": asdict(_extract_pcm(raw)),
            "pitch": asdict(analyze_pitch_pcm(raw)),
        })),
        "private": "must-not-appear-in-response",
    }


class FakeResults:
    def __init__(self):
        self.rows = {SOURCE: result(8192), CANDIDATE: result(16384)}
        self.revoked = set()
        self.failure = False
        self.calls = []

    def get_result(self, principal, workspace, recording):
        self.calls.append((principal, workspace, recording))
        if self.failure:
            raise RuntimeError("private database exception")
        if principal not in (OWNER, VIEWER) or principal in self.revoked or workspace != SPACE:
            return None
        return self.rows.get(recording)


class FakeVectors:
    def __init__(self, results):
        self.results = results
        self.indexed = {}
        self.search_calls = []
        self.index_calls = []
        self.hidden_job = uuid4()

    def index_result(self, principal, workspace, recording, job_id, descriptor):
        self.index_calls.append((principal, workspace, recording, job_id, descriptor))
        current = self.results.get_result(principal, workspace, recording)
        if principal != OWNER or current is None or current["job_id"] != job_id:
            return False
        self.indexed[recording] = descriptor
        return True

    def search(self, principal, workspace, query, **kwargs):
        self.search_calls.append((principal, workspace, query, kwargs))
        if principal not in (OWNER, VIEWER) or principal in self.results.revoked or workspace != SPACE:
            return []
        # Include an inaccessible candidate to verify end-to-end omission by
        # the actual search service; never trust indexed data alone.
        return [
            {"recording_id": CANDIDATE, "job_id": self.results.rows[CANDIDATE]["job_id"],
             "distance": 0.999},
            {"recording_id": HIDDEN, "job_id": self.hidden_job, "distance": 0.0},
        ]


class SearchApiTests(unittest.TestCase):
    def setUp(self):
        self.results = FakeResults()
        self.vectors = FakeVectors(self.results)
        self.identities = {"owner": OWNER, "viewer": VIEWER, "outside": OUTSIDER}
        self.client = TestClient(create_app(
            None, self.identities.get,
            analysis_result_store=self.results,
            retrieval_vector_store=self.vectors,
        ))
        self.addCleanup(self.client.close)

    @staticmethod
    def auth(who="owner"):
        return {"Authorization": "Bearer " + who}

    def test_disabled_by_default_and_incomplete_config(self):
        with TestClient(create_app(None, self.identities.get)) as client:
            self.assertEqual(client.get(SEARCH, headers=self.auth()).status_code, 404)
            self.assertEqual(client.post(INDEX, headers=self.auth()).status_code, 404)
        for kwargs in ({"analysis_result_store": self.results},
                       {"retrieval_vector_store": self.vectors}):
            with self.assertRaises(ValueError):
                create_app(None, self.identities.get, **kwargs)

    def test_authentication_and_cross_workspace_fail_closed(self):
        for path, method in ((SEARCH, "GET"), (INDEX, "POST")):
            self.assertEqual(self.client.request(method, path).status_code, 401)
            self.assertEqual(self.client.request(method, path, headers=self.auth("unknown")).status_code, 401)
        self.assertEqual(self.results.calls, [])
        for path, method in ((SEARCH, "GET"), (INDEX, "POST")):
            denied = self.client.request(method, path, headers=self.auth("outside"))
            other_space = self.client.request(method, path.replace(str(SPACE), str(OTHER_SPACE)),
                                              headers=self.auth())
            missing = self.client.request(method, path.replace(str(SOURCE), str(HIDDEN)),
                                          headers=self.auth())
            for response in (denied, other_space, missing):
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), denied.json())
                self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(self.vectors.search_calls, [])
        self.assertEqual(self.vectors.index_calls, [])

    def test_index_is_idempotent_and_denies_viewer(self):
        denied = self.client.post(INDEX, headers=self.auth("viewer"))
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(self.vectors.indexed, {})
        for _ in range(2):
            response = self.client.post(INDEX, headers=self.auth())
            self.assertEqual(response.status_code, 204, response.text)
            self.assertEqual(response.content, b"")
            self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(set(self.vectors.indexed), {SOURCE})
        principal, workspace, recording, job, descriptor = self.vectors.index_calls[-1]
        self.assertEqual((principal, workspace, recording, job),
                         (OWNER, SPACE, SOURCE, self.results.rows[SOURCE]["job_id"]))
        self.assertIsNotNone(descriptor.acoustic_vector)

    def test_ranked_response_contains_only_safe_measured_evidence(self):
        response = self.client.get(SEARCH, params={"limit": 1}, headers=self.auth("viewer"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(set(data), {"status", "component", "transposition_invariant",
                                    "source_span_seconds", "matches", "limitations"})
        self.assertEqual(data["status"], "ranked")
        self.assertEqual(data["source_span_seconds"], [0.0, 1.0])
        self.assertEqual(len(data["matches"]), 1)
        match = data["matches"][0]
        self.assertEqual(set(match), {"recording_id", "analysis_span_seconds", "selected_distance", "evidence"})
        self.assertEqual(match["recording_id"], str(CANDIDATE))
        self.assertEqual(match["analysis_span_seconds"], [0.0, 1.0])
        self.assertGreater(match["selected_distance"], 0)
        self.assertNotEqual(match["selected_distance"], 0.999)
        self.assertEqual(set(match["evidence"]),
                         {"version", "acoustic_distance", "pitch_class_distance", "candidate_rotation"})
        self.assertIsNone(match["evidence"]["pitch_class_distance"])
        self.assertIn("distances_not_calibrated_match_confidence", data["limitations"])
        for forbidden in (str(HIDDEN), str(self.results.rows[SOURCE]["job_id"]),
                          "acoustic_vector", "private", "payload", "must-not-appear"):
            self.assertNotIn(forbidden, response.text)
        self.assertEqual(self.vectors.search_calls[-1][0:2], (VIEWER, SPACE))

    def test_invalid_client_parameters_rejected_without_store_access(self):
        invalid = [
            {"limit": 0}, {"limit": 11}, {"limit": "not-a-number"},
            {"component": "melody"}, {"transposition_invariant": True},
            {"workspace_id": str(OTHER_SPACE)}, {"principal_id": str(OWNER)},
            {"vector": "secret-value-should-not-echo"},
        ]
        for params in invalid:
            response = self.client.get(SEARCH, params=params, headers=self.auth())
            self.assertEqual(response.status_code, 422, (params, response.text))
            self.assertEqual(response.json(), {"detail": "Invalid request"})
        duplicate = self.client.get(SEARCH + "?limit=1&limit=2", headers=self.auth())
        self.assertEqual(duplicate.status_code, 422)
        self.assertEqual(self.client.post(INDEX, params={"vector": "1"}, headers=self.auth()).status_code, 422)
        for method, path in (("GET", SEARCH), ("POST", INDEX)):
            response = self.client.request(method, path, headers=self.auth(),
                                           json={"vector": [0.1, 0.2]})
            self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self.results.calls, [])

    def test_unsupported_evidence_and_error_and_revocation(self):
        response = self.client.get(SEARCH, params={"component": "pitch_class",
                                                   "transposition_invariant": True},
                                   headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "insufficient_query_evidence")
        self.assertEqual(response.json()["matches"], [])
        self.assertEqual(self.vectors.search_calls, [])
        self.results.revoked.add(VIEWER)
        self.assertEqual(self.client.get(SEARCH, headers=self.auth("viewer")).status_code, 404)
        self.results.rows[SOURCE] = result(0)
        response = self.client.get(SEARCH, headers=self.auth())
        self.assertEqual(response.json()["status"], "insufficient_query_evidence")
        self.assertEqual(self.client.post(INDEX, headers=self.auth()).status_code, 404)
        self.results.failure = True
        for method, path in (("GET", SEARCH), ("POST", INDEX)):
            response = self.client.request(method, path, headers=self.auth())
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "Retrieval service unavailable"})
            self.assertNotIn("private database exception", response.text)

    def test_request_budget_shared_with_other_auth_routes(self):
        with TestClient(create_app(None, self.identities.get,
                                   auth_budget=RequestBudget(1, 0),
                                   analysis_result_store=self.results,
                                   retrieval_vector_store=self.vectors)) as client:
            self.assertEqual(client.get(SEARCH, headers=self.auth()).status_code, 200)
            response = client.post(INDEX, headers=self.auth())
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "1")
        self.assertEqual(self.vectors.index_calls, [])


if __name__ == "__main__":
    unittest.main()
