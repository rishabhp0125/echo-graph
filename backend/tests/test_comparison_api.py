"""HTTP comparison boundary tests using abstract measured feature fixtures."""
from dataclasses import replace
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from echograph.api import RequestBudget, create_app
from echograph.temporal_alignment import AlignmentResult, ALIGNMENT_VERSION, TimeSpan
from test_temporal_alignment import VALUES, evidence, payload


OWNER, VIEWER, OUTSIDER, SPACE, SOURCE, CANDIDATE, OTHER, MISSING = (
    UUID(int=i) for i in range(1, 9)
)
PATH = f"/api/workspaces/{SPACE}/recordings/{SOURCE}/compare/{CANDIDATE}"


class FakeResults:
    def __init__(self):
        self.rows = {
            SOURCE: dict(job_id=uuid4(), schema_version="analysis-result-v1",
                         payload=payload(evidence((450.0, 450.0, *VALUES, 500.0)))),
            CANDIDATE: dict(job_id=uuid4(), schema_version="analysis-result-v1",
                            payload=payload(evidence((700.0, *VALUES, 600.0, 600.0)))),
        }
        self.calls = []
        self.revoke_after_first = False
        self.fail = False

    def get_pair(self, principal, workspace, source, candidate):
        self.calls.append((principal, workspace, source, candidate))
        if self.fail:
            raise RuntimeError("private database details")
        if (principal not in (OWNER, VIEWER) or workspace != SPACE
                or source not in self.rows or candidate not in self.rows
                or (self.revoke_after_first and len(self.calls) > 1)):
            return None
        return self.rows[source], self.rows[candidate]


class ComparisonApiTests(unittest.TestCase):
    def setUp(self):
        self.results = FakeResults()
        self.verifier = {"owner": OWNER, "viewer": VIEWER, "outside": OUTSIDER}.get
        self.client = TestClient(create_app(None, self.verifier,
                                            analysis_result_store=self.results,
                                            retrieval_vector_store=object()))
        self.addCleanup(self.client.close)

    @staticmethod
    def auth(who="owner"):
        return {"Authorization": "Bearer " + who}

    def test_not_enabled_by_default(self):
        with TestClient(create_app(None, self.verifier)) as client:
            self.assertEqual(client.get(PATH, headers=self.auth()).status_code, 404)
            self.assertEqual(self.results.calls, [])

    def test_auth_then_scoped_uniform_denial(self):
        self.assertEqual(self.client.get(PATH).status_code, 401)
        self.assertEqual(self.client.get(PATH, headers=self.auth("unknown")).status_code, 401)
        self.assertEqual(self.results.calls, [])
        for path, who in (
            (PATH, "outside"), (PATH.replace(str(SPACE), str(OTHER)), "owner"),
            (PATH.replace(str(SOURCE), str(MISSING)), "owner"),
            (PATH.replace(str(CANDIDATE), str(MISSING)), "owner"),
        ):
            response = self.client.get(path, headers=self.auth(who))
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "Comparison unavailable"})
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_aligned_measured_allowlisted_spans_and_revocation(self):
        response = self.client.get(PATH, headers=self.auth("viewer"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(set(data), {
            "version", "status", "reason", "source_span", "candidate_span",
            "matched_observations", "source_coverage", "candidate_coverage",
            "pitch_error_cents", "unmatched_source_before", "unmatched_source_after",
            "unmatched_candidate_before", "unmatched_candidate_after", "limitations",
        })
        self.assertEqual(data["status"], "aligned")
        self.assertIsNone(data["reason"])
        self.assertEqual(data["source_span"]["start_seconds"], 1.0)
        self.assertEqual(data["candidate_span"]["start_seconds"], 0.5)
        self.assertEqual(data["unmatched_source_before"], {"start_seconds": 0.0, "end_seconds": 1.0})
        self.assertEqual(data["matched_observations"], 10)
        self.assertEqual(data["pitch_error_cents"], 0)
        self.assertIn("heuristic_evidence_not_calibrated_confidence", data["limitations"])
        for forbidden in ("pitch_hz", "payload", "job_id", "trace", str(self.results.rows[SOURCE]["job_id"])):
            self.assertNotIn(forbidden, response.text)
        self.assertEqual(self.results.calls, [(VIEWER, SPACE, SOURCE, CANDIDATE)] * 2)
        self.results.calls.clear()
        self.results.revoke_after_first = True
        revoked = self.client.get(PATH, headers=self.auth("viewer"))
        self.assertEqual(revoked.status_code, 404)
        self.assertEqual(revoked.json(), {"detail": "Comparison unavailable"})
        self.assertEqual(len(self.results.calls), 2)

    def test_abstention_has_no_spans_or_metrics(self):
        self.results.rows[SOURCE]["payload"] = payload(evidence(VALUES), silent=True)
        response = self.client.get(PATH, headers=self.auth())
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["status"], "abstained")
        self.assertEqual(data["reason"], "insufficient_acoustic_evidence")
        self.assertEqual(data["matched_observations"], 0)
        for key in ("source_span", "candidate_span", "source_coverage", "candidate_coverage",
                    "pitch_error_cents", "unmatched_source_before", "unmatched_candidate_after"):
            self.assertIsNone(data[key])

    def test_body_query_bad_path_and_self_rejected(self):
        for path, options in (
            (PATH + "?secret=private-value", {}),
            (PATH, {"json": {"claim": "private-value"}}),
            (PATH.replace(str(SOURCE), "bad-id"), {}),
            (PATH.replace(str(CANDIDATE), str(SOURCE)), {}),
        ):
            response = self.client.request("GET", path, headers=self.auth(), **options)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json(), {"detail": "Invalid request"})
        self.assertEqual(self.results.calls, [])

    def test_error_and_malformed_result_fails_closed(self):
        self.results.fail = True
        response = self.client.get(PATH, headers=self.auth())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Comparison service unavailable"})
        for broken in (
            AlignmentResult(ALIGNMENT_VERSION, "abstained", "private-value"),
            AlignmentResult(ALIGNMENT_VERSION, "abstained", "insufficient_acoustic_evidence",
                            source_span=TimeSpan(0, 1)),
            AlignmentResult(ALIGNMENT_VERSION, "aligned", None, matched_observations=8),
        ):
            with patch("echograph.comparison_api.compare_recordings", return_value=broken):
                response = self.client.get(PATH, headers=self.auth())
            self.assertEqual(response.status_code, 503, response.text)
            self.assertEqual(response.json(), {"detail": "Comparison service unavailable"})

    def test_shared_auth_budget(self):
        with TestClient(create_app(None, self.verifier, auth_budget=RequestBudget(1, 0),
                                   analysis_result_store=self.results,
                                   retrieval_vector_store=object())) as client:
            self.assertEqual(client.get(PATH, headers=self.auth()).status_code, 200)
            self.assertEqual(client.get(PATH, headers=self.auth()).status_code, 429)
        self.assertEqual(len(self.results.calls), 2)


if __name__ == "__main__":
    unittest.main()
