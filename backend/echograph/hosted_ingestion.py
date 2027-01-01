"""Unwired, trusted hosted ingestion coordinator for validated private bytes.

Only a caller that has already authenticated, authorized and decoded a bounded
immutable snapshot may call this. It is not an HTTP handler or a general file
upload interface. Never log the ticket, object key, content, or provider details.
"""
from hashlib import sha256
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from .hosted_storage import HostedObjectTransport
from .hosted_upload_reservations import HostedUploadReservation, HostedUploadReservations
from .media_validation import AudioValidation, UploadMetadata
from .private_storage import StorageError
from .recording_store import _validate_input


class HostedRecordingIngestion:
    def __init__(self, reservations: HostedUploadReservations,
                 transport: HostedObjectTransport):
        self._reservations = reservations
        self._transport = transport

    def ingest(self, principal_id: UUID, workspace_id: UUID,
               metadata: UploadMetadata, validated: AudioValidation,
               content: bytes) -> UUID:
        """Reserve, fence, write, privately verify, and atomically register.

        Never resend or delete on error: the provider or database outcome
        may be ambiguous. A failed or revoked started attempt retains its
        capacity and exact immutable key for separately authorized recovery.
        The returned UUID is available only after the promotion commit succeeds.
        """
        if type(principal_id) is not UUID or type(workspace_id) is not UUID:
            raise ValueError("Invalid hosted ingestion identifiers")
        metadata = _validate_input(metadata, validated)
        if (type(content) is not bytes or len(content) != validated.size_bytes
                or sha256(content).hexdigest() != validated.sha256_hex):
            raise StorageError("Validated recording changed")

        try:
            ticket = self._reservations.reserve(principal_id, workspace_id, validated)
            if (type(ticket) is not HostedUploadReservation
                    or ticket.principal_id != principal_id
                    or ticket.workspace_id != workspace_id
                    or type(ticket.object_key) is not UUID
                    or type(ticket.attempt_token) is not UUID
                    or ticket.size_bytes != validated.size_bytes
                    or ticket.sha256_hex != validated.sha256_hex):
                raise StorageError("Hosted allocation mismatch")
            if self._reservations.begin(ticket) is not True:
                raise StorageError("Hosted upload not authorized")
            evidence = {"expected_size": validated.size_bytes,
                        "expected_sha256": validated.sha256_hex}
            self._transport.upload_verified(ticket.object_key, content, **evidence)
            # Internal verification of the exact reserved immutable snapshot.
            # Never publish/read back to the requester. The trusted store
            # rechecks current membership at promotion; revocation prevents
            # registration even if a transfer was already in progress.
            confirmed = self._transport.read_verified(ticket.object_key, **evidence)
            if type(confirmed) is not bytes or confirmed != content:
                raise StorageError("Hosted object verification failed")
            # A durable completion fence distinguishes this positively
            # completed one-shot write from timeouts or ambiguous writes.
            # It grants no additional recording access. An active owner may
            # later queue this exact orphan, but never automatically erase it.
            if self._reservations.mark_quiescent_verified(ticket) is not True:
                raise StorageError("Hosted completion not confirmed")
            return self._reservations.promote(ticket, metadata, validated)
        except SQLAlchemyError:
            # Commit may have succeeded even if the connection failed.
            raise StorageError("Hosted ingestion unavailable") from None
