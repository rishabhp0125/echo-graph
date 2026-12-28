"""Authorized internal two-recording comparison; no raw audio or public route."""
from uuid import UUID

from .temporal_alignment import AlignmentResult, align_authorized_results


def _pair_jobs(pair):
    if (
        type(pair) is not tuple or len(pair) != 2
        or any(type(row) is not dict or row.get("schema_version") != "analysis-result-v1"
               or not isinstance(row.get("job_id"), UUID)
               or type(row.get("payload")) is not dict for row in pair)
        or pair[0]["job_id"] == pair[1]["job_id"]
    ):
        return None
    return pair[0]["job_id"], pair[1]["job_id"]


def compare_recordings(results, principal_id: UUID, workspace_id: UUID, source_id: UUID,
                       candidate_id: UUID) -> AlignmentResult | None:
    """Return numerical evidence only after both rows are authorized afresh.

    ResultStore.get_pair checks both rows in a consistent snapshot. Job results
    are immutable per job; re-read both after bounded computation and suppress
    every score/span if either disappeared or changed. None deliberately
    conflates inaccessible, missing, unsupported outer schema, and revoked
    pairs. Caller must derive principal from trusted authentication; this is
    not a lock spanning network publication or calibrated similarity proof.
    """
    if not all(isinstance(v, UUID) for v in
               (principal_id, workspace_id, source_id, candidate_id)) or source_id == candidate_id:
        raise ValueError("Invalid comparison scope")
    args = (principal_id, workspace_id, source_id, candidate_id)
    pair = results.get_pair(*args)
    jobs = _pair_jobs(pair)
    if jobs is None:
        return None
    evidence = align_authorized_results(pair[0]["payload"], pair[1]["payload"])
    current = results.get_pair(*args)
    if _pair_jobs(current) != jobs:
        return None
    return evidence
