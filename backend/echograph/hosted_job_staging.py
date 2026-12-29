"""Bind hosted private read staging to an existing worker-only lease.

The shared HostedReadStaging owns byte verification and its process-local
capacity bound. This adapter adds the existing database entitlement check;
it neither creates a hosted worker nor expands database privileges.
"""
from contextlib import contextmanager
from typing import TYPE_CHECKING
from uuid import UUID

from .hosted_adapter import HostedReadStaging
from .job_contract import JobLease, MAX_ANALYSIS_ATTEMPTS

if TYPE_CHECKING:
    from .result_store import WorkerResultStore


class LeasedHostedReadStaging:
    """One trusted job's staging adapter; never accept a lease from HTTP input.

    Bind the lease returned by WorkerJobStore.claim_next(), the worker-role
    WorkerResultStore, and a shared HostedReadStaging instance. Each callback
    reads the currently authorized lease's DB input using its existing
    security-definer function. No authorization decision is cached; in
    particular the staging caller cannot authorize a different key, size or
    digest. The shared adapter rechecks after download before handing over
    staged bytes.

    This is not a lock over decoding or a substitute for the worker's
    existing pre-decode and atomic result-publication checks. Not wired to
    production, and does not implement remote deletion or reconciliation.
    """

    def __init__(self, staging: HostedReadStaging, results: "WorkerResultStore",
                 lease: JobLease):
        if (not isinstance(lease, JobLease)
                or not all(isinstance(value, UUID) for value in
                           (lease.id, lease.workspace_id, lease.recording_id, lease.token))
                or type(lease.attempt) is not int
                or not 1 <= lease.attempt <= MAX_ANALYSIS_ATTEMPTS):
            raise ValueError("Invalid analysis lease")
        self._staging = staging
        self._results = results
        self._lease = lease

    def _authorize(self, key: UUID, size: int, digest: str) -> bool:
        # The scoped store verifies active requester, rights attestation,
        # recording existence, lease status/fence and actual DB-clock expiry.
        # A separate fresh query on each invocation detects committed
        # revocation/deletion/reclaim without leaking the metadata to clients.
        source = self._results.get_input(self._lease)
        return (source is not None
                and source.object_key == key
                and source.validation.size_bytes == size
                and source.validation.sha256_hex == digest)

    @contextmanager
    def stage_object(self, object_key: UUID, *, expected_size: int,
                     expected_sha256: str):
        with self._staging.stage_object(
            object_key, expected_size=expected_size,
            expected_sha256=expected_sha256, authorize=self._authorize,
        ) as staged:
            yield staged
