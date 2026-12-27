"""Dependency-free public status, safe errors and bounded worker contract."""
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


MAX_ANALYSIS_ATTEMPTS = 3
ANALYSIS_LEASE_SECONDS = 180
ANALYSIS_RETRY_SECONDS = 30


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"  # Reserved until atomic durable result persistence exists.
    FAILED = "failed"


class FailureCode(StrEnum):
    DECODE_FAILED = "decode_failed"
    PROCESSING_FAILED = "processing_failed"
    LEASE_EXPIRED = "lease_expired"


class JobAccessDenied(Exception):
    """Nonexistent or unauthorized recording/job. Do not distinguish in responses."""


@dataclass(frozen=True, slots=True, repr=False)
class JobLease:
    """Worker-only fencing credential. Never expose its token to clients."""

    id: UUID
    workspace_id: UUID
    recording_id: UUID
    token: UUID
    attempt: int
    lease_expires_at: datetime
