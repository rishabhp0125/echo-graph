"""Durable owner-authorized recording erasure; internal worker only.

The recording and its existing DB derivatives disappear atomically with
creation of a pending erasure. Physical erasure is a separate step: storage
failures must keep the pending record (and its quota reservation) intact.
Object keys and storage errors must never be exposed via a public API.
"""
from typing import Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine


class _ErasureStorage(Protocol):
    def delete(self, object_key: UUID) -> None:
        """Repeat-safe exact-object deletion; raise unless deletion is established."""
        ...


class DeletionStore:
    """Trusted API: principal comes from verified authentication."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def request(self, principal_id: UUID, workspace_id: UUID, recording_id: UUID) -> bool:
        """Request erasure; False is indistinguishable for denied/missing/deleted.

        True means access was revoked and the original queued for erasure,
        not that the bytes (including any temporary analysis copies) are gone.
        """
        if not all(isinstance(value, UUID) for value in (principal_id, workspace_id, recording_id)):
            raise ValueError("Invalid deletion identifier")
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                return bool(conn.execute(text("""
                    SELECT echograph.request_recording_deletion(:principal,:workspace,:recording)
                """), dict(principal=principal_id, workspace=workspace_id, recording=recording_id)).scalar_one())


class DeletionWorkerStore:
    """Trusted worker with separate credentials; no externally accessible route."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def process_next(self, storage: _ErasureStorage) -> bool:
        """Erase one queued original, never client-supplied keys or paths.

        Only bounded, repeat-safe exact-object storage implementations are eligible.
        Keep the DB row locked while deleting; only acknowledge on success.
        If commit fails after remote deletion, a later attempt must not
        acknowledge an ambiguous missing object. Retain pending work until
        trusted reconciliation establishes erasure. No spin-retry or drain.
        """
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                key = conn.execute(text("SELECT echograph.lock_next_recording_deletion()")).scalar_one()
                if key is None:
                    return False
                if not isinstance(key, UUID):
                    raise RuntimeError("Invalid queued deletion")
                storage.delete(key)
                if conn.execute(text("SELECT echograph.ack_recording_deletion(:key)"),
                                {"key": key}).scalar_one() is not True:
                    raise RuntimeError("Queued deletion acknowledgment failed")
                return True
