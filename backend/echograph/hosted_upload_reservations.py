"""Internal durable capacity reservation before any hosted object write.

No HTTP route or provider operation is performed here. A ticket is server-only
and never returned to a client or logged. A started ticket cannot be cancelled on age, absence or ambiguous provider
response. Capacity remains held until atomic promotion or an authorized
recovery transition after positively verified write completion.
"""
from dataclasses import dataclass
import re
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .media_validation import AudioValidation, MAX_FILE_BYTES, UploadMetadata
from .recording_store import _validate_input
from .private_storage import StorageError
from .recording_contract import (
    DuplicateRecording, RecordingAccessDenied, RecordingQuotaExceeded,
)


@dataclass(frozen=True, repr=False)
class HostedUploadReservation:
    principal_id: UUID
    workspace_id: UUID
    object_key: UUID
    attempt_token: UUID
    size_bytes: int
    sha256_hex: str


@dataclass(frozen=True, repr=False)
class HostedRecoveryCandidate:
    """Internal, exact, state-fenced recovery handle; never serialize or log."""

    workspace_id: UUID
    object_key: UUID
    attempt_token: UUID
    recovery_state: str


_RECOVERY_STATES = ("unstarted", "verified_quiescent")


class HostedUploadReservations:
    """Trusted API role only; do not accept tickets or validation from clients."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def reserve(self, principal_id: UUID, workspace_id: UUID,
                validated: AudioValidation) -> HostedUploadReservation:
        if (type(principal_id) is not UUID or type(workspace_id) is not UUID
                or not isinstance(validated, AudioValidation)
                or type(validated.size_bytes) is not int
                or not 0 < validated.size_bytes <= MAX_FILE_BYTES
                or not isinstance(validated.sha256_hex, str)
                or re.fullmatch(r"[0-9a-f]{64}", validated.sha256_hex) is None):
            raise ValueError("Invalid hosted allocation")
        ticket = HostedUploadReservation(
            principal_id, workspace_id, uuid4(), uuid4(),
            validated.size_bytes, validated.sha256_hex,
        )
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                outcome = conn.execute(text("""
                    SELECT echograph.reserve_hosted_upload(:p,:w,:k,:t,:s,
                        CAST(:d AS varchar))
                """), {**self._arguments(ticket), "s": ticket.size_bytes,
                         "d": ticket.sha256_hex}).scalar_one()
                if outcome == "denied":
                    raise RecordingAccessDenied("Recording access denied")
                if outcome == "duplicate":
                    raise DuplicateRecording("Recording already exists")
                if outcome == "quota":
                    raise RecordingQuotaExceeded("Recording allocation limit reached")
                if outcome != "reserved":
                    raise StorageError("Hosted allocation unavailable")
        return ticket

    @staticmethod
    def _arguments(ticket: HostedUploadReservation) -> dict:
        if (type(ticket) is not HostedUploadReservation
                or not all(type(v) is UUID for v in (
                    ticket.principal_id, ticket.workspace_id,
                    ticket.object_key, ticket.attempt_token))):
            raise ValueError("Invalid hosted allocation ticket")
        return {"p": ticket.principal_id, "w": ticket.workspace_id,
                "k": ticket.object_key, "t": ticket.attempt_token}

    def _transition(self, ticket: HostedUploadReservation, statement) -> bool:
        arguments = self._arguments(ticket)
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                return conn.execute(statement, arguments).scalar_one() is True

    def begin(self, ticket: HostedUploadReservation) -> bool:
        """One-shot fence, committed before any network request may begin."""
        return self._transition(ticket, text("""
            SELECT echograph.begin_hosted_upload(:p,:w,:k,:t)
        """))

    def cancel_unstarted(self, ticket: HostedUploadReservation) -> bool:
        """Cancel only a never-started currently authorized reservation."""
        return self._transition(ticket, text("""
            SELECT echograph.cancel_unstarted_hosted_upload(:p,:w,:k,:t)
        """))

    def mark_quiescent_verified(self, ticket: HostedUploadReservation) -> bool:
        """Record a conclusively completed one-shot write and exact readback.

        Only the trusted ingestion coordinator may invoke this after upload
        acknowledgment and matching readback, when there are no outstanding
        writes. It grants no access and transfers no capacity. A revoked
        uploader may have finished the transfer; record that fact without
        granting that uploader recovery or promotion authority.
        """
        arguments = self._arguments(ticket)
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                return conn.execute(text("""
                    SELECT echograph.mark_hosted_upload_quiescent(
                        :p,:w,:k,:t,:s,CAST(:d AS varchar))
                """), {**arguments, "s": ticket.size_bytes,
                       "d": ticket.sha256_hex}).scalar_one() is True

    def recover(self, owner_id: UUID, ticket: HostedUploadReservation) -> str:
        """One exact owner-authorized recovery; no public route or provider I/O.

        A never-started reservation may be cancelled. A positively completed
        write may be queued for erasure without releasing its capacity.
        Otherwise fail closed. Tickets come from trusted server state only.
        """
        if type(owner_id) is not UUID:
            raise ValueError("Invalid recovery principal")
        arguments = self._arguments(ticket)
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                result = conn.execute(text("""
                    SELECT echograph.recover_hosted_upload(:owner,:w,:k,:t)
                """), {**arguments, "owner": owner_id}).scalar_one()
                if result not in ("cancelled", "queued", "unavailable"):
                    raise StorageError("Hosted recovery unavailable")
                return result

    def list_recovery_candidates(self, owner_id: UUID, workspace_id: UUID,
                                 limit: int = 10) -> list[HostedRecoveryCandidate]:
        """Discover a bounded set of eligible lost tickets for a current owner.

        A candidate is not authorization to mutate or transfer an object.
        No uncertain started reservation is listed. This is not a public
        API, and callers must never return the candidate fields to clients.
        """
        if (type(owner_id) is not UUID or type(workspace_id) is not UUID
                or type(limit) is not int or not 1 <= limit <= 10):
            raise ValueError("Invalid recovery discovery request")
        try:
            with self._engine.connect() as conn:
                conn = conn.execution_options(isolation_level="READ COMMITTED")
                with conn.begin():
                    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                    rows = conn.execute(text("""
                        SELECT object_key,attempt_token,recovery_state
                        FROM echograph.list_hosted_upload_recovery_candidates(
                            :owner,:workspace,:limit)
                    """), {"owner": owner_id, "workspace": workspace_id,
                           "limit": limit}).fetchmany(limit + 1)
                    if (len(rows) > limit
                            or any(type(row.object_key) is not UUID
                                   or type(row.attempt_token) is not UUID
                                   or row.recovery_state not in _RECOVERY_STATES
                                   for row in rows)
                            or len({row.object_key for row in rows}) != len(rows)
                            or len({row.attempt_token for row in rows}) != len(rows)):
                        raise StorageError("Hosted recovery inventory unavailable")
                    return [HostedRecoveryCandidate(workspace_id, row.object_key,
                                                    row.attempt_token, row.recovery_state)
                            for row in rows]
        except SQLAlchemyError:
            raise StorageError("Hosted recovery inventory unavailable") from None

    def recover_candidate(self, owner_id: UUID, candidate: HostedRecoveryCandidate) -> str:
        """Recover one explicitly chosen internal candidate, rechecking its state.

        No provider I/O. A stale state (including unstarted -> completed)
        cannot silently change cancellation into queuing physical erasure.
        Never invoke automatically from inventory results or accept a
        client-constructed candidate.
        """
        if (type(owner_id) is not UUID or type(candidate) is not HostedRecoveryCandidate
                or not all(type(v) is UUID for v in (candidate.workspace_id,
                    candidate.object_key, candidate.attempt_token))
                or candidate.recovery_state not in _RECOVERY_STATES):
            raise ValueError("Invalid recovery candidate")
        try:
            with self._engine.connect() as conn:
                conn = conn.execution_options(isolation_level="READ COMMITTED")
                with conn.begin():
                    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                    result = conn.execute(text("""
                        SELECT echograph.recover_discovered_hosted_upload(
                            :owner,:workspace,:key,:token,:state)
                    """), {"owner": owner_id, "workspace": candidate.workspace_id,
                           "key": candidate.object_key, "token": candidate.attempt_token,
                           "state": candidate.recovery_state}).scalar_one()
                    expected = ("cancelled" if candidate.recovery_state == "unstarted"
                                else "queued")
                    if result not in (expected, "unavailable"):
                        raise StorageError("Hosted recovery unavailable")
                    return result
        except SQLAlchemyError:
            raise StorageError("Hosted recovery unavailable") from None

    def promote(self, ticket: HostedUploadReservation, metadata: UploadMetadata,
                validated: AudioValidation) -> UUID:
        """Trusted coordinator only after exact provider upload and readback.

        SQL fences the started ticket and checks current membership, rights,
        size and digest. The database cannot verify the external provider;
        this method must not be exposed separately to untrusted callers.
        """
        arguments = self._arguments(ticket)
        metadata = _validate_input(metadata, validated)
        if (ticket.size_bytes != validated.size_bytes
                or ticket.sha256_hex != validated.sha256_hex):
            raise StorageError("Hosted allocation mismatch")
        recording_id = uuid4()
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                promoted = conn.execute(text("""
                    SELECT echograph.promote_hosted_upload(
                        :p,:w,:k,:t,:recording,:size,CAST(:digest AS varchar),
                        CAST(:filename AS varchar),CAST(:title AS varchar),
                        CAST(:content_type AS varchar),:authorized,
                        CAST(:duration AS double precision),:sample_rate,
                        :channels,CAST(:codec AS text),CAST(:format AS text))
                """), {**arguments, "recording": recording_id,
                       "size": validated.size_bytes, "digest": validated.sha256_hex,
                       "filename": metadata.filename, "title": metadata.title,
                       "content_type": metadata.content_type,
                       "authorized": metadata.authorized,
                       "duration": validated.duration_seconds,
                       "sample_rate": validated.sample_rate,
                       "channels": validated.channels, "codec": validated.codec,
                       "format": validated.format}).scalar_one()
                if promoted is not True:
                    raise StorageError("Hosted registration not confirmed")
        return recording_id
