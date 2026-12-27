"""Internal bounded search of an already-analyzed authorized recording.

Candidates come from the current workspace's private acoustic index, then
are independently authorized and rehydrated from their authoritative result.
No client descriptors, external audio, alignment or calibrated match claims.
"""
from dataclasses import dataclass
from uuid import UUID

from .retrieval_features import DescriptorDistance, DescriptorError
from .retrieval_index_contract import (
    CandidateDescriptor, descriptor_from_result, rank_authorized_candidates,
)


MAX_SEARCH_CANDIDATES = 10  # current bounded workspace recording cap
RESULT_SCHEMA = "analysis-result-v1"
LIMITATIONS = (
    "whole_analyzed_recording_not_matched_passage",
    "indexed_candidates_only",
    "acoustic_statistics_and_optional_unordered_pitch_classes",
    "distances_not_calibrated_match_confidence",
)


@dataclass(frozen=True, repr=False)
class RecordingMatch:
    recording_id: UUID
    analysis_span_seconds: tuple[float, float]
    selected_distance: float
    evidence: DescriptorDistance


@dataclass(frozen=True, repr=False)
class RecordingSearchResult:
    status: str
    component: str
    transposition_invariant: bool
    source_span_seconds: tuple[float, float] | None
    matches: tuple[RecordingMatch, ...]
    limitations: tuple[str, ...] = LIMITATIONS


def _read(results, principal, workspace, recording):
    row = results.get_result(principal, workspace, recording)
    if (
        type(row) is not dict or row.get("schema_version") != RESULT_SCHEMA
        or not isinstance(row.get("job_id"), UUID)
    ):
        return None
    return row


def search_recording(
    results, vectors, principal_id: UUID, workspace_id: UUID, recording_id: UUID,
    *, component: str = "acoustic", limit: int = 5,
    transposition_invariant: bool = False,
) -> RecordingSearchResult:
    """Return measured candidate distances, never a determination of melody.

    Principal identity must come from authenticated server context; inputs are
    UUIDs, not credentials or authorization proofs. ResultStore and
    RetrievalVectorStore enforce current workspace grants. The acoustic index
    supplies up to ten candidates (the current whole-workspace cap); re-ranking
    uses the requested component and never fuses missing evidence into a score.
    An optional pitch-class histogram rotation is not proof of transposition.

    Re-read the source after candidate validation to discard work if its job
    disappeared/changed or authorization was revoked. An inaccessible source
    and an absent source are indistinguishable. No candidate ID or distance
    survives a stale job or failed candidate re-read. The final source check
    is the authorization observation, not a lock across a future HTTP
    response: integrations must preserve current grant checks at publication.
    """
    if (
        not all(isinstance(value, UUID) for value in
                (principal_id, workspace_id, recording_id))
        or component not in ("acoustic", "pitch_class")
        or type(limit) is not int or not 1 <= limit <= MAX_SEARCH_CANDIDATES
        or type(transposition_invariant) is not bool
        or (transposition_invariant and component != "pitch_class")
    ):
        raise ValueError("Invalid recording search request")

    def response(status, span=None, matches=()):
        return RecordingSearchResult(status, component, transposition_invariant,
                                     span, matches)

    source = _read(results, principal_id, workspace_id, recording_id)
    if source is None:
        return response("source_unavailable")
    query = descriptor_from_result(source.get("payload"))
    selected = query.acoustic_vector if component == "acoustic" else query.pitch_vector
    if query.acoustic_vector is None or selected is None:
        return response("insufficient_query_evidence")
    source_span = (0.0, float(source["payload"]["acoustic"]["duration_seconds"]))

    # Full current bounded workspace pool, independent of final result limit.
    # The acoustic index admits all indexed descriptors (even those lacking
    # pitch). This also avoids pre-filtering away rotated pitch histograms.
    rows = vectors.search(
        principal_id, workspace_id, query, component="acoustic",
        limit=MAX_SEARCH_CANDIDATES, exclude_recording_id=recording_id,
    )
    if type(rows) is not list or len(rows) > MAX_SEARCH_CANDIDATES:
        raise DescriptorError("Invalid candidate response")

    candidates = []
    spans = {}
    candidate_jobs = {}
    seen = set()
    for index_row in rows:
        if type(index_row) is not dict:
            raise DescriptorError("Invalid candidate response")
        candidate_id, job_id = index_row.get("recording_id"), index_row.get("job_id")
        if not isinstance(candidate_id, UUID) or not isinstance(job_id, UUID):
            raise DescriptorError("Invalid candidate response")
        if candidate_id == recording_id or candidate_id in seen:
            raise DescriptorError("Invalid candidate response")
        seen.add(candidate_id)
        candidate = _read(results, principal_id, workspace_id, candidate_id)
        if candidate is None or candidate["job_id"] != job_id:
            continue
        descriptor = descriptor_from_result(candidate.get("payload"))
        candidates.append(CandidateDescriptor(candidate_id, descriptor))
        candidate_jobs[candidate_id] = job_id
        spans[candidate_id] = (0.0, float(candidate["payload"]["acoustic"]["duration_seconds"]))

    ranked = rank_authorized_candidates(
        query, tuple(candidates), component=component, limit=MAX_SEARCH_CANDIDATES,
        transposition_invariant=transposition_invariant,
    )
    # Revalidate each selected candidate immediately before building the
    # response. A candidate deleted/replaced during ranking is omitted; lower
    # ranked fresh candidates may fill the requested limit. No stale score.
    matches = []
    for row in ranked:
        current_candidate = _read(results, principal_id, workspace_id, row.recording_id)
        if current_candidate is None or current_candidate["job_id"] != candidate_jobs[row.recording_id]:
            continue
        matches.append(RecordingMatch(row.recording_id, spans[row.recording_id],
                                      row.selected_distance, row.evidence))
        if len(matches) == limit:
            break
    # Authorization and exact source result identity are observed again before
    # returning any derived distances. Result rows are immutable per job.
    current = _read(results, principal_id, workspace_id, recording_id)
    if current is None or current["job_id"] != source["job_id"]:
        return response("source_unavailable")
    return response("ranked" if matches else "no_comparable_candidates",
                    source_span, tuple(matches))
