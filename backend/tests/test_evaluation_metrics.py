"""Abstract-label arithmetic tests, not a corpus or measured retrieval run."""
from copy import deepcopy
from dataclasses import asdict
import unittest

from echograph.evaluation_metrics import EvaluationError, evaluate_rankings
from test_evaluation_manifest import record


def fixture():
    corpus = ["candidate-a", "candidate-b", "candidate-c"]
    query_ids = ["query-a", "query-b", "query-c", "query-d", "query-e", "query-f"]
    manifest = [record(key) for key in corpus + query_ids]

    def query(key, relevant):
        return {"query_id": key, "judgment_evidence_id": "not-real-judgment",
                "relevant_ids": relevant,
                "nonrelevant_ids": [key for key in corpus if key not in relevant]}

    def attempt(key, status, ranking, latency):
        return {"query_id": key, "status": status, "ranked_ids": ranking, "latency_ms": latency}

    protocol = {"split": "test", "k": 2, "corpus_ids": corpus,
                "queries": [
                    query("query-a", ["candidate-a", "candidate-b"]),
                    query("query-b", ["candidate-c"]),
                    query("query-c", ["candidate-b"]),
                    query("query-d", []),
                    query("query-e", []),
                    query("query-f", []),
                ]}
    results = {"config_id": "abstract-not-a-model", "attempts": [
        attempt("query-a", "ranked", ["candidate-c", "candidate-a"], 6),
        attempt("query-b", "abstained", [], 5),
        attempt("query-c", "failed", [], 4),
        attempt("query-d", "ranked", ["candidate-b"], 3),
        attempt("query-e", "abstained", [], 2),
        attempt("query-f", "failed", [], 1),
    ]}
    return manifest, protocol, results


class EvaluationMetricTests(unittest.TestCase):
    def test_known_macro_counts_and_latency(self):
        result = evaluate_rankings(*fixture())
        self.assertEqual((result.split, result.k, result.corpus_size, result.query_count),
                         ("test", 2, 3, 6))
        self.assertEqual((result.positive_queries, result.negative_queries), (3, 3))
        self.assertEqual((result.ranked_queries, result.abstained_queries, result.failed_queries), (2, 2, 2))
        self.assertAlmostEqual(result.recall_at_k, .5 / 3)
        self.assertAlmostEqual(result.precision_at_k, .5 / 3)
        self.assertAlmostEqual(result.mrr_at_k, .5 / 3)
        self.assertAlmostEqual(result.negative_false_return_rate, 1 / 3)
        self.assertAlmostEqual(result.negative_abstention_rate, 1 / 3)
        self.assertEqual((result.latency_count, result.mean_latency_ms, result.p95_latency_ms), (6, 3.5, 6))

    def test_precision_denominator_stays_at_k_and_group_not_label(self):
        manifest, protocol, results = fixture()
        # All mock rows share the same idea/performer group intentionally.
        # Only explicit human-adjudicated positives count; group is not a label.
        protocol["queries"] = protocol["queries"][:1]
        results["attempts"] = results["attempts"][:1]
        protocol["queries"][0].update(relevant_ids=["candidate-a"],
                                      nonrelevant_ids=["candidate-b", "candidate-c"])
        results["attempts"][0]["ranked_ids"] = ["candidate-a"]
        summary = evaluate_rankings(manifest, protocol, results)
        self.assertEqual((summary.recall_at_k, summary.precision_at_k, summary.mrr_at_k), (1, .5, 1))
        self.assertIsNone(summary.negative_false_return_rate)

    def test_all_negative_undefined_positive_metrics(self):
        manifest, protocol, results = fixture()
        protocol["queries"] = protocol["queries"][3:]
        results["attempts"] = results["attempts"][3:]
        result = evaluate_rankings(manifest, protocol, results)
        self.assertIsNone(result.recall_at_k)
        self.assertIsNone(result.precision_at_k)
        self.assertIsNone(result.mrr_at_k)
        self.assertAlmostEqual(result.negative_false_return_rate, 1 / 3)
        self.assertAlmostEqual(result.negative_abstention_rate, 1 / 3)
        self.assertEqual(result.failed_queries, 1)

    def test_latency_missing_kept_distinct_from_zero(self):
        manifest, protocol, results = fixture()
        results["attempts"][0]["latency_ms"] = None
        results["attempts"][1]["latency_ms"] = 0
        result = evaluate_rankings(manifest, protocol, results)
        self.assertEqual(result.latency_count, 5)
        self.assertIsNone(result.mean_latency_ms)
        self.assertIsNone(result.p95_latency_ms)

    def test_rejects_wrong_split_rights_and_group_leakage(self):
        for modify in [
            lambda m, p: p.update(split="train"),
            lambda m, p: p.update(split="validation"),
            lambda m, p: m[0].update(authorization_status="revoked"),
            lambda m, p: m[0].update(allowed_uses=["private_analysis"]),
            lambda m, p: m[-1].update(split="train", allowed_uses=["training"]),
            lambda m, p: m[-1].update(split="validation", idea_group="heldout-idea",
                                      performer_group="heldout-performer"),
        ]:
            manifest, protocol, results = fixture()
            modify(manifest, protocol)
            with self.assertRaises(EvaluationError):
                evaluate_rankings(manifest, protocol, results)

    def test_rejects_incomplete_conflicting_or_invalid_judgments(self):
        for change in [
            {"relevant_ids": ["candidate-a"], "nonrelevant_ids": ["candidate-c"]},
            {"nonrelevant_ids": ["candidate-a", "candidate-c"]},
            {"relevant_ids": ["candidate-a", "candidate-a"]},
            {"relevant_ids": ["foreign", "candidate-b"]},
            {"judgment_evidence_id": "https://private.invalid/"},
            {"query_id": "candidate-a"},
            {"query_id": "query-b"},
            {"query_id": "missing"},
            {"relevant_ids": [{}]},
            {"unknown": "private"},
        ]:
            manifest, protocol, results = fixture()
            protocol["queries"][0].update(change)
            with self.assertRaises(EvaluationError):
                evaluate_rankings(manifest, protocol, results)

    def test_rejects_invalid_corpus_and_k(self):
        for patch in [
            {"k": True}, {"k": 0}, {"k": 4}, {"k": 1.5},
            {"corpus_ids": []}, {"corpus_ids": ["candidate-a"] * 2001},
            {"corpus_ids": ["candidate-a", "candidate-a"]},
            {"corpus_ids": ["candidate-a", "foreign"]}, {"queries": []},
            {"queries": [None] * 501},
        ]:
            manifest, protocol, results = fixture()
            protocol.update(patch)
            with self.assertRaises(EvaluationError):
                evaluate_rankings(manifest, protocol, results)

    def test_rejects_malformed_attempts_and_rankings(self):
        for change in [
            {"query_id": "foreign"}, {"query_id": "query-b"}, {"status": "unavailable"},
            {"status": "failed"}, {"status": "abstained"},
            {"ranked_ids": []}, {"ranked_ids": ["candidate-a"] * 2},
            {"ranked_ids": ["candidate-a", "candidate-b", "candidate-c"]},
            {"ranked_ids": ["query-a"]}, {"ranked_ids": ["foreign"]},
            {"ranked_ids": [{"private": "file"}]},
            {"latency_ms": True}, {"latency_ms": float("nan")}, {"latency_ms": float("inf")},
            {"latency_ms": -1}, {"latency_ms": 10**400}, {"latency_ms": "2"},
        ]:
            manifest, protocol, results = fixture()
            results["attempts"][0].update(change)
            with self.assertRaises(EvaluationError):
                evaluate_rankings(manifest, protocol, results)

    def test_attempt_count_config_and_privacy(self):
        manifest, protocol, results = fixture()
        for attempts in (results["attempts"][:-1], results["attempts"] + [deepcopy(results["attempts"][0])]):
            with self.assertRaises(EvaluationError):
                evaluate_rankings(manifest, protocol, dict(results, attempts=attempts))
        secret = "https://private.invalid/credential"
        with self.assertRaises(EvaluationError) as raised:
            evaluate_rankings(manifest, protocol, dict(results, config_id=secret))
        self.assertNotIn(secret, str(raised.exception))
        summary = str(asdict(evaluate_rankings(manifest, protocol, results)))
        for value in ("candidate-a", "query-a", "not-real-judgment", "abstract-not-a-model"):
            self.assertNotIn(value, summary)

    def test_malformed_top_level(self):
        manifest, protocol, results = fixture()
        for inputs in [(None, protocol, results), (manifest, [], results),
                       (manifest, protocol, []), (manifest, dict(protocol, extra="x"), results),
                       (manifest, protocol, dict(results, extra="x"))]:
            with self.assertRaises(EvaluationError):
                evaluate_rankings(*inputs)


if __name__ == "__main__":
    unittest.main()
