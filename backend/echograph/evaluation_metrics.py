"""Offline, metadata-only metrics for an explicitly judged retrieval protocol.

This computes arithmetic on steward-supplied observations, not retrieval itself.
No audio, network, credentials, or persistence is accessed. Neither rights nor
correctness of the judgments, run provenance, or recorded latency can be
established by these structural checks.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from statistics import fmean

from .evaluation_manifest import ManifestError, validate_manifest

MAX_RECORDS = 10_000
MAX_CORPUS = 2_000
MAX_QUERIES = 500
MAX_JUDGMENTS = 100_000
MAX_K = 100
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


class EvaluationError(ValueError):
    """Invalid evaluation input; diagnostics never contain supplied values."""


@dataclass(frozen=True, slots=True)
class EvaluationSummary:
    split: str
    k: int
    corpus_size: int
    query_count: int
    positive_queries: int
    negative_queries: int
    ranked_queries: int
    abstained_queries: int
    failed_queries: int
    # Macro, over positive queries (abstentions and failures count as zero).
    recall_at_k: float | None
    precision_at_k: float | None
    mrr_at_k: float | None
    # Distinguish correct abstention and false returns on unrelated queries.
    negative_false_return_rate: float | None
    negative_abstention_rate: float | None
    latency_count: int
    mean_latency_ms: float | None
    p95_latency_ms: float | None


def _fields(value: object, fields: set[str]) -> dict:
    if type(value) is not dict or set(value) != fields:
        raise EvaluationError("Missing or unexpected evaluation fields")
    return value


def _id(value: object) -> str:
    if type(value) is not str or not _ID.fullmatch(value):
        raise EvaluationError("Invalid opaque evaluation identifier")
    return value


def _ids(value: object, *, maximum: int) -> tuple[str, ...]:
    if type(value) is not list or len(value) > maximum:
        raise EvaluationError("Invalid or oversized identifier list")
    ids = tuple(_id(item) for item in value)
    if len(set(ids)) != len(ids):
        raise EvaluationError("Duplicate evaluation identifier")
    return ids


def _latency(value: object) -> float | None:
    if value is None:
        return None
    # Reject bool, nonfinite/negative, huge integers, and unreasonable
    # duration (a bounded local attempt must not run more than a day).
    if type(value) not in (int, float) or not 0 <= value <= 86_400_000:
        raise EvaluationError("Invalid measured latency")
    return float(value)


def evaluate_rankings(
    manifest_payload: object, protocol_payload: object, results_payload: object,
) -> EvaluationSummary:
    """Validate and score one held-out split and one fixed candidate corpus.

    Every query must be exhaustively adjudicated against this corpus before a
    run. Every query must have exactly one completed attempt, including failure
    or abstention. Positives are explicit labels, never inferred from grouping.
    K is the maximum requested retrieval depth, fixed for the whole run.
    """
    if type(manifest_payload) is not list or not 0 < len(manifest_payload) <= MAX_RECORDS:
        raise EvaluationError("Invalid or oversized evaluation manifest")
    try:
        manifest = validate_manifest(manifest_payload)
    except ManifestError:
        raise EvaluationError("Evaluation manifest rejected") from None

    protocol = _fields(protocol_payload, {"split", "k", "corpus_ids", "queries"})
    split, k = protocol["split"], protocol["k"]
    if type(split) is not str or split not in {"validation", "test"}:
        raise EvaluationError("Evaluation requires a held-out split")
    permitted = {row.record_id for row in manifest.records_for("evaluation", split=split)}
    corpus = set(_ids(protocol["corpus_ids"], maximum=MAX_CORPUS))
    if not corpus or not corpus <= permitted:
        raise EvaluationError("Corpus not entirely permitted in selected split")
    if type(k) is not int or not 1 <= k <= min(MAX_K, len(corpus)):
        raise EvaluationError("Invalid retrieval depth")

    queries = protocol["queries"]
    if (type(queries) is not list or not 0 < len(queries) <= MAX_QUERIES
            or len(queries) * len(corpus) > MAX_JUDGMENTS):
        raise EvaluationError("Invalid or oversized judgment matrix")
    positives: dict[str, set[str]] = {}
    for item in queries:
        query = _fields(item, {"query_id", "judgment_evidence_id", "relevant_ids", "nonrelevant_ids"})
        query_id = _id(query["query_id"])
        _id(query["judgment_evidence_id"])
        if query_id in corpus or query_id in positives or query_id not in permitted:
            raise EvaluationError("Duplicate, self-matching or out-of-split query")
        relevant = set(_ids(query["relevant_ids"], maximum=len(corpus)))
        nonrelevant = set(_ids(query["nonrelevant_ids"], maximum=len(corpus)))
        if relevant & nonrelevant or relevant | nonrelevant != corpus:
            raise EvaluationError("Judgments must partition the full candidate corpus")
        positives[query_id] = relevant

    results = _fields(results_payload, {"config_id", "attempts"})
    _id(results["config_id"])
    attempts = results["attempts"]
    if type(attempts) is not list or len(attempts) != len(positives):
        raise EvaluationError("Exactly one attempt per query required")

    seen: set[str] = set()
    recalls: list[float] = []
    precisions: list[float] = []
    reciprocal_ranks: list[float] = []
    latencies: list[float] = []
    ranked = abstained = failed = false_returns = negative_abstentions = 0
    for item in attempts:
        attempt = _fields(item, {"query_id", "status", "ranked_ids", "latency_ms"})
        query_id = _id(attempt["query_id"])
        if query_id in seen or query_id not in positives:
            raise EvaluationError("Unexpected or duplicate query attempt")
        seen.add(query_id)
        status = attempt["status"]
        if type(status) is not str or status not in {"ranked", "abstained", "failed"}:
            raise EvaluationError("Invalid attempt status")
        ranking = _ids(attempt["ranked_ids"], maximum=k)
        if (status == "ranked") != bool(ranking) or not set(ranking) <= corpus:
            raise EvaluationError("Ranking inconsistent with attempt status or corpus")
        elapsed = _latency(attempt["latency_ms"])
        if elapsed is not None:
            latencies.append(elapsed)

        ranked += status == "ranked"
        abstained += status == "abstained"
        failed += status == "failed"
        relevant = positives[query_id]
        if relevant:
            hits = len(relevant.intersection(ranking))
            recalls.append(hits / len(relevant))
            # Use the requested K even if the algorithm returns fewer results.
            precisions.append(hits / k)
            reciprocal_ranks.append(next((1 / rank for rank, candidate in enumerate(ranking, 1)
                                          if candidate in relevant), 0.0))
        else:
            false_returns += status == "ranked"
            negative_abstentions += status == "abstained"

    positive_count = len(recalls)
    negative_count = len(positives) - positive_count
    # Never silently omit a failed attempt's outcome; absent latency is not 0.
    # A latency distribution is reported only if every attempt was timed.
    complete_latency = len(latencies) == len(positives)
    return EvaluationSummary(
        split=split, k=k, corpus_size=len(corpus), query_count=len(positives),
        positive_queries=positive_count, negative_queries=negative_count,
        ranked_queries=ranked, abstained_queries=abstained, failed_queries=failed,
        recall_at_k=fmean(recalls) if positive_count else None,
        precision_at_k=fmean(precisions) if positive_count else None,
        mrr_at_k=fmean(reciprocal_ranks) if positive_count else None,
        negative_false_return_rate=false_returns / negative_count if negative_count else None,
        negative_abstention_rate=negative_abstentions / negative_count if negative_count else None,
        latency_count=len(latencies),
        mean_latency_ms=fmean(latencies) if complete_latency else None,
        p95_latency_ms=sorted(latencies)[math.ceil(.95 * len(latencies)) - 1] if complete_latency else None,
    )
