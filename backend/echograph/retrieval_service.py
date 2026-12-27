"""Internal authorized indexing from a persisted analysis, never client vectors."""
from .retrieval_index_contract import descriptor_from_result


def index_authorized_result(results, vectors, principal_id, workspace_id, recording_id) -> bool:
    """Index a current result if sufficient evidence and still authorized.

    The result read and vector write independently enforce current membership;
    the write verifies the exact completed job ID. No descriptor or recording
    data is returned to the caller from this method.
    """
    row = results.get_result(principal_id, workspace_id, recording_id)
    if row is None or row["schema_version"] != "analysis-result-v1":
        return False
    descriptor = descriptor_from_result(row["payload"])
    if descriptor.acoustic_vector is None and descriptor.pitch_vector is None:
        return False
    return vectors.index_result(principal_id, workspace_id, recording_id,
                                row["job_id"], descriptor)
