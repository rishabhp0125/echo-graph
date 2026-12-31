"""Internal durable capacity reservation before any hosted object write.

No HTTP route or provider operation is performed here. A ticket is server-only
and never returned to a client or logged. A started ticket cannot be cancelled:
a lost commit or provider response is ambiguous and must retain capacity until
verified atomic promotion or a future reconciliation protocol resolves it.
"""
from dataclasses import dataclass
import re
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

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
