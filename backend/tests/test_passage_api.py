"""Actual HTTP and internal alignment of abstract numeric evidence, never music."""
from threading import Event, Thread
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from echograph.api import create_app
from echograph.passage_search import PassageMatch, PassageSearchResult
from echograph.retrieval_index_contract import descriptor_from_result
from echograph.temporal_alignment import AlignmentResult, ALIGNMENT_VERSION
from test_temporal_alignment import VALUES, evidence, payload


OWNER, VIEWER, OUTSIDE, SPACE, SOURCE, CANDIDATE, HIDDEN, OTHER_SPACE = (
    UUID(int=i) for i in range(1, 9)
)
PATH = f"/api/workspaces/{SPACE}/recordings/{SOURCE}/passages"


def row(values, *, silent=False):
    return dict(job_id=uuid4(), schema_version="analysis-result-v1",
                payload=payload(evidence(values), silent=silent))


class Results:
    def __init__(self):
        self.rows = {SOURCE: row((450.0, 450.0, *VALUES, 500.0)),
                     CANDIDATE: row((700.0, *VALUES, 600.0, 600.0))}
        self.calls = []
        self.revoked = False
        self.revoke_pair = False
        self.fail = False
        self.pairs = 0

    def get_result(self, principal, workspace, recording):
        self.calls.append((principal, workspace, recording))
        if self.fail:
            raise ValueError("private diagnostic")
        if self.revoked or principal not in (OWNER, VIEWER) or workspace != SPACE:
            return None
        return self.rows.get(recording)

    def get_pair(self, principal, workspace, source, candidate):
        self.pairs += 1
        if self.revoke_pair and self.pairs > 2:
            return None
        a = self.get_result(principal, workspace, source)
        b = self.get_result(principal, workspace, candidate)
        return (a, b) if a is not None and b is not None else None


class Vectors:
    def __init__(self, results):
        self.results = results
        self.calls = []
    def search(self, principal, workspace, query, **kwargs):
        self.calls.append((principal, workspace, kwargs))
        return [{"recording_id": CANDIDATE, "job_id": self.results.rows[CANDIDATE]["job_id"]},
                {"recording_id": HIDDEN, "job_id": uuid4()}]


class PassageApiTests(unittest.TestCase):
    def setUp(self):
        self.results = Results()
        self.vectors = Vectors(self.results)
        self.identity = {"owner": OWNER, "viewer": VIEWER, "outside": OUTSIDE}.get
        self.app = create_app(None, self.identity, analysis_result_store=self.results,
                              retrieval_vector_store=self.vectors)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    @staticmethod
    def auth(who="owner"):
        return {"Authorization": "Bearer " + who}

    def test_authentication_scope_and_default(self):
        with TestClient(create_app(None, self.identity)) as client:
            self.assertEqual(client.get(PATH, headers=self.auth()).status_code, 404)
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.assertEqual(self.client.get(PATH, headers=self.auth("unknown")).status_code, 401)
        self.assertEqual(self.results.calls, [])
        for path, who in ((PATH, "outside"), (PATH.replace(str(SPACE), str(OTHER_SPACE)), "owner"),
                          (PATH.replace(str(SOURCE), str(HIDDEN)), "owner")):
            res = self.client.get(path, headers=self.auth(who))
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.json(), {"detail": "Analysis not found"})
            self.assertEqual(res.headers["cache-control"], "no-store")
        self.assertEqual(self.vectors.calls, [])

    def test_authorized_real_passage_and_allowlist(self):
        # Sparse absolute-frequency evidence is not contingent on a 12-bin histogram.
        self.assertIsNone(descriptor_from_result(self.results.rows[SOURCE]["payload"]).pitch_vector)
        res = self.client.get(PATH, params={"limit": 1}, headers=self.auth("viewer"))
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(set(data), {"status", "matches", "limitations"})
        self.assertEqual(data["status"], "ranked")
        self.assertEqual(len(data["matches"]), 1)
        match = data["matches"][0]
        self.assertEqual(set(match), {"recording_id", "alignment"})
        self.assertEqual(match["recording_id"], str(CANDIDATE))
        self.assertEqual(match["alignment"]["matched_observations"], 10)
        self.assertEqual(match["alignment"]["source_span"]["start_seconds"], 1)
        self.assertEqual(match["alignment"]["candidate_span"]["start_seconds"], .5)
        self.assertIn("ranking_not_calibrated_match_confidence", data["limitations"])
        self.assertEqual(self.vectors.calls, [(VIEWER, SPACE, {"component": "acoustic",
            "limit": 10, "exclude_recording_id": SOURCE})])
        for forbidden in ("job_id", "payload", "pitch_hz", "acoustic_vector", str(HIDDEN)):
            self.assertNotIn(forbidden, res.text)

    def test_revocation_abstention_and_stale_pair(self):
        self.results.revoke_pair = True
        res = self.client.get(PATH, headers=self.auth())
        self.assertEqual(res.json()["status"], "no_comparable_passages")
        self.assertEqual(res.json()["matches"], [])
        self.results.revoked = True
        self.assertEqual(self.client.get(PATH, headers=self.auth()).status_code, 404)
        self.results.revoked = False
        self.results.rows[SOURCE] = row(VALUES, silent=True)
        res = self.client.get(PATH, headers=self.auth())
        self.assertEqual(res.json()["status"], "insufficient_query_evidence")
        self.assertEqual(res.json()["matches"], [])

    def test_invalid_parameters_bodies_and_errors(self):
        for path in (PATH + "?limit=1&limit=2", PATH + "?limit=0",
                     PATH + "?limit=11", PATH + "?feature=private-diagnostic",
                     PATH.replace(str(SOURCE), "not-a-uuid")):
            res = self.client.get(path, headers=self.auth())
            self.assertEqual(res.status_code, 422, res.text)
            self.assertEqual(res.json(), {"detail": "Invalid request"})
        self.assertEqual(self.client.request("GET", PATH, headers=self.auth(),
                         json={"secret": "private-diagnostic"}).status_code, 422)
        self.assertEqual(self.results.calls, [])
        self.results.fail = True
        res = self.client.get(PATH, headers=self.auth())
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json(), {"detail": "Passage search unavailable"})

    def test_inconsistent_internal_result_fails_closed(self):
        invalid = PassageSearchResult("ranked", (PassageMatch(CANDIDATE,
            AlignmentResult(ALIGNMENT_VERSION, "abstained", "insufficient_acoustic_evidence")),))
        with patch("echograph.passage_api.search_passages", return_value=invalid):
            res = self.client.get(PATH, headers=self.auth())
            self.assertEqual(res.status_code, 503)

    def test_concurrency_gate_releases_after_failure(self):
        entered, release = Event(), Event()
        responses = []
        def blocking(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError("Timed out waiting for test release")
            raise RuntimeError("private diagnostic")
        def call():
            with TestClient(self.app) as client:
                responses.append(client.get(PATH, headers=self.auth()).status_code)
        with patch("echograph.passage_api.search_passages", side_effect=blocking):
            thread = Thread(target=call)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                res = self.client.get(PATH, headers=self.auth())
                self.assertEqual(res.status_code, 429)
                self.assertEqual(res.headers["retry-after"], "1")
            finally:
                release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(responses, [503])
        self.assertEqual(self.client.get(PATH, headers=self.auth()).status_code, 200)


if __name__ == "__main__":
    unittest.main()
