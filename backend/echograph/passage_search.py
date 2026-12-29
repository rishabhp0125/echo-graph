"""Internal bounded passage re-ranking over current authorized indexed results.

No client vectors, audio reconstruction, calibrated match probability, or
public route. A success is only numerical sparse absolute-pitch evidence.
"""
from dataclasses import dataclass
from uuid import UUID

from .comparison_service import _pair_jobs
from .recording_search import MAX_SEARCH_CANDIDATES, _read
from .retrieval_features import DescriptorError
from .retrieval_index_contract import _pitch, descriptor_from_result
from .temporal_alignment import AlignmentResult, align_authorized_results, has_sufficient_pitch_observations


@dataclass(frozen=True, repr=False)
class PassageMatch:
    recording_id: UUID
    alignment: AlignmentResult


@dataclass(frozen=True, repr=False)
class PassageSearchResult:
    status: str
    matches: tuple[PassageMatch, ...] = ()
    limitations: tuple[str, ...] = (
        "indexed_candidates_only",
        "bounded_sparse_absolute_pitch_alignment",
        "abstentions_excluded",
        "ranking_not_calibrated_match_confidence",
    )


def search_passages(results, vectors, principal_id, workspace_id, recording_id,
                     *, limit=5) -> PassageSearchResult:
    """Rank at most the current ten indexed candidates by passage evidence.

    Store methods enforce current grants; use paired result snapshots, exact
    source/index job identity, and fresh paired reads before publication.
    Longer matching observation counts rank first, then coverage, then error.
    This heuristic is unvalidated on a rights-cleared corpus.
    """
    if not all(isinstance(v, UUID) for v in (principal_id, workspace_id, recording_id)) or (
        type(limit) is not int or not 1 <= limit <= MAX_SEARCH_CANDIDATES
    ):
        raise ValueError("Invalid passage search request")
    scope = (principal_id, workspace_id, recording_id)
    source = _read(results, *scope)
    if source is None:
        return PassageSearchResult("source_unavailable")
    query = descriptor_from_result(source["payload"])
    if query.acoustic_vector is None or not has_sufficient_pitch_observations(_pitch(source["payload"]["pitch"])):
        return PassageSearchResult("insufficient_query_evidence")
    rows = vectors.search(
        principal_id, workspace_id, query, component="acoustic",
        limit=MAX_SEARCH_CANDIDATES, exclude_recording_id=recording_id,
    )
    if type(rows) is not list or len(rows) > MAX_SEARCH_CANDIDATES:
        raise DescriptorError("Invalid candidate response")
    seen = set()
    aligned = []
    for row in rows:
        if type(row) is not dict:
            raise DescriptorError("Invalid candidate response")
        candidate, job = row.get("recording_id"), row.get("job_id")
        if (not isinstance(candidate, UUID) or not isinstance(job, UUID)
                or candidate == recording_id or candidate in seen):
            raise DescriptorError("Invalid candidate response")
        seen.add(candidate)
        pair = results.get_pair(*scope, candidate)
        jobs = (source["job_id"], job)
        if _pair_jobs(pair) != jobs:
            continue
        evidence = align_authorized_results(pair[0]["payload"], pair[1]["payload"])
        if evidence.status == "aligned":
            aligned.append((candidate, jobs, evidence))
    aligned.sort(key=lambda item: (
        -item[2].matched_observations,
        -min(item[2].source_coverage, item[2].candidate_coverage),
        item[2].pitch_error_cents,
        item[0].int,
    ))
    matches = []
    for candidate, jobs, evidence in aligned:
        if _pair_jobs(results.get_pair(*scope, candidate)) == jobs:
            matches.append(PassageMatch(candidate, evidence))
            if len(matches) == limit:
                break
    current = _read(results, *scope)
    if current is None or current["job_id"] != source["job_id"]:
        return PassageSearchResult("source_unavailable")
    return PassageSearchResult("ranked" if matches else "no_comparable_passages", tuple(matches))
