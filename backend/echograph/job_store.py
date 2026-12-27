"""Durable, scoped analysis queue; no audio bytes, result artifacts or free-form errors.

API callers resolve authenticated principals server-side. The queue is bounded
to one job per registered recording, and the recording store already enforces
workspace/deployment recording quotas. Worker callers must be trusted and must
use a separate database role. Success is reserved for a future atomic result
persistence transaction; this slice intentionally cannot mark a job completed.
"""
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .job_contract import (
    ANALYSIS_LEASE_SECONDS, ANALYSIS_RETRY_SECONDS, MAX_ANALYSIS_ATTEMPTS,
    FailureCode, JobAccessDenied, JobLease,
)


_SAFE_FIELDS = ("id", "workspace_id", "recording_id", "status", "attempts",
                "failure_code", "created_at", "updated_at")
_SAFE_COLUMNS = ", ".join(_SAFE_FIELDS)
_SCOPED_SAFE_COLUMNS = ", ".join(f"j.{field}" for field in _SAFE_FIELDS)

# Authorize mutation and recording scope on the same SQL snapshot. The unique
# key serializes duplicate enqueue attempts across processes without creating
# duplicate jobs. A nonmember or viewer never sees a duplicate outcome.
_ENQUEUE_SQL = text(f"""
INSERT INTO echograph.analysis_jobs (id, workspace_id, recording_id)
SELECT :id, r.workspace_id, r.id
FROM echograph.recordings r
JOIN echograph.workspace_memberships m ON m.workspace_id=r.workspace_id
WHERE r.workspace_id=:workspace_id AND r.id=:recording_id
  AND m.user_id=:principal_id AND m.active
  AND m.role IN ('owner', 'editor', 'contributor')
ON CONFLICT (recording_id) DO NOTHING
RETURNING {_SAFE_COLUMNS}
""")


def _ids(*values: UUID) -> None:
    if not all(isinstance(value, UUID) for value in values):
        raise ValueError("Invalid analysis job identifier")


def _scope(principal_id: UUID, workspace_id: UUID, recording_id: UUID) -> dict:
    _ids(principal_id, workspace_id, recording_id)
    return dict(principal_id=principal_id, workspace_id=workspace_id, recording_id=recording_id)


def _safe_row(row) -> dict | None:
    return None if row is None else {field: row[field] for field in _SAFE_FIELDS}


def _get_existing(conn, values: dict, *, enqueue_permission: bool):
    # SQL constant, not derived from untrusted input.
    roles = "('owner','editor','contributor')" if enqueue_permission else "('owner','editor','contributor','viewer')"
    return conn.execute(text(f"""
        SELECT {_SCOPED_SAFE_COLUMNS}
        FROM echograph.analysis_jobs j
        JOIN echograph.workspace_memberships m ON m.workspace_id=j.workspace_id
        WHERE j.workspace_id=:workspace_id AND j.recording_id=:recording_id
          AND m.user_id=:principal_id AND m.active AND m.role IN {roles}
    """), values).mappings().one_or_none()


class JobStore:
    """User-facing enqueue and status; worker credentials are never returned."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def enqueue(self, principal_id: UUID, workspace_id: UUID, recording_id: UUID) -> dict:
        values = _scope(principal_id, workspace_id, recording_id)
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                row = conn.execute(_ENQUEUE_SQL, {**values, "id": uuid4()}).mappings().one_or_none()
                if row is None:
                    # READ COMMITTED gives a fresh snapshot after the unique
                    # conflict wait. Recheck permission, including revocation,
                    # before returning the winning job.
                    row = _get_existing(conn, values, enqueue_permission=True)
                result = _safe_row(row)
                if result is None:
                    raise JobAccessDenied("Analysis job access denied")
                return result

    def get_status(self, principal_id: UUID, workspace_id: UUID, recording_id: UUID) -> dict | None:
        values = _scope(principal_id, workspace_id, recording_id)
        with self._engine.connect() as conn:
            return _safe_row(_get_existing(conn, values, enqueue_permission=False))


# Recover expired jobs that used their last attempt. SKIP LOCKED avoids
# interfering with another worker's transaction. The number of jobs is capped
# by the recording quota.
_EXPIRE_SQL = text("""
WITH expired AS (
    SELECT id FROM echograph.analysis_jobs
    WHERE status='running' AND attempts>=:max_attempts
      AND lease_expires_at<=statement_timestamp()
    FOR UPDATE SKIP LOCKED
)
UPDATE echograph.analysis_jobs j
SET status='failed', failure_code='lease_expired', lease_token=NULL,
    lease_expires_at=NULL, updated_at=statement_timestamp()
FROM expired WHERE j.id=expired.id
""")

_CLAIM_SQL = text("""
WITH candidate AS (
    SELECT id FROM echograph.analysis_jobs
    WHERE attempts<:max_attempts AND (
        (status='queued' AND available_at<=statement_timestamp())
        OR (status='running' AND lease_expires_at<=statement_timestamp())
    )
    ORDER BY available_at, created_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
)
UPDATE echograph.analysis_jobs j
SET status='running', attempts=attempts+1, failure_code=NULL,
    lease_token=:token,
    lease_expires_at=statement_timestamp()+(:lease_seconds * interval '1 second'),
    updated_at=statement_timestamp()
FROM candidate WHERE j.id=candidate.id
RETURNING j.id, j.workspace_id, j.recording_id, j.lease_token, j.attempts, j.lease_expires_at
""")

_FAIL_SQL = text("""
UPDATE echograph.analysis_jobs
SET status=CASE WHEN :retryable AND attempts<:max_attempts THEN 'queued' ELSE 'failed' END,
    failure_code=:failure_code, lease_token=NULL, lease_expires_at=NULL,
    available_at=statement_timestamp()+(:retry_seconds * interval '1 second'),
    updated_at=statement_timestamp()
WHERE id=:id AND workspace_id=:workspace_id AND recording_id=:recording_id
  AND attempts=:attempt AND lease_token=:token AND status='running'
  AND lease_expires_at>statement_timestamp()
RETURNING id
""")


class WorkerJobStore:
    """Trusted worker only: atomically claim and record safe bounded failures.

    No success transition, underlying storage access, results, or deployed
    worker is implemented in this queue slice.
    """

    def __init__(self, engine: Engine):
        self._engine = engine

    def claim_next(self) -> JobLease | None:
        with self._engine.begin() as conn:
            conn.execute(_EXPIRE_SQL, {"max_attempts": MAX_ANALYSIS_ATTEMPTS})
            row = conn.execute(_CLAIM_SQL, {"max_attempts": MAX_ANALYSIS_ATTEMPTS,
                                           "lease_seconds": ANALYSIS_LEASE_SECONDS,
                                           "token": uuid4()}).one_or_none()
            if row is None:
                return None
            return JobLease(row.id, row.workspace_id, row.recording_id,
                            row.lease_token, row.attempts, row.lease_expires_at)

    def fail(self, lease: JobLease, code: FailureCode, *, retryable: bool) -> bool:
        if not isinstance(lease, JobLease) or not isinstance(code, FailureCode) or type(retryable) is not bool:
            raise ValueError("Invalid analysis failure")
        # Lease expiry is set by the queue, not reported as a processing error
        # by a worker; the recovery path sets this code.
        if code is FailureCode.LEASE_EXPIRED:
            raise ValueError("Invalid analysis failure")
        _ids(lease.id, lease.workspace_id, lease.recording_id, lease.token)
        if type(lease.attempt) is not int or not 1 <= lease.attempt <= MAX_ANALYSIS_ATTEMPTS:
            raise ValueError("Invalid analysis lease")
        with self._engine.begin() as conn:
            row = conn.execute(_FAIL_SQL, {
                "id": lease.id, "workspace_id": lease.workspace_id,
                "recording_id": lease.recording_id, "attempt": lease.attempt,
                "token": lease.token, "failure_code": code.value, "retryable": retryable,
                "max_attempts": MAX_ANALYSIS_ATTEMPTS, "retry_seconds": ANALYSIS_RETRY_SECONDS,
            }).one_or_none()
            return row is not None
