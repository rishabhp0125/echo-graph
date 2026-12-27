"""Authorized exact pgvector candidate retrieval; internal trusted descriptors only."""
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .retrieval_features import DescriptorError, RetrievalDescriptor, _validate_descriptor


def _ids(*values):
    if not all(isinstance(value, UUID) for value in values):
        raise ValueError("Invalid retrieval scope")


class RetrievalVectorStore:
    """Server-only result index; do not pass client vectors or unscoped query evidence."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def index_result(self, principal_id: UUID, workspace_id: UUID, recording_id: UUID,
                     job_id: UUID, descriptor: RetrievalDescriptor) -> bool:
        _ids(principal_id, workspace_id, recording_id, job_id)
        _validate_descriptor(descriptor)
        if descriptor.acoustic_vector is None:
            raise DescriptorError("Insufficient retrieval evidence")
        with self._engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return bool(conn.execute(text("""
                SELECT echograph.index_retrieval_result(
                    :principal, :workspace, :recording, :job,
                    CAST(:acoustic AS real[]), CAST(:pitch AS real[]))
            """), {
                "principal": principal_id, "workspace": workspace_id, "recording": recording_id,
                "job": job_id, "acoustic": list(descriptor.acoustic_vector),
                "pitch": list(descriptor.pitch_vector) if descriptor.pitch_vector is not None else None,
            }).scalar_one())

    def search(self, principal_id: UUID, workspace_id: UUID, query: RetrievalDescriptor,
               *, component: str = "acoustic", limit: int = 10,
               exclude_recording_id: UUID | None = None) -> list[dict]:
        _ids(principal_id, workspace_id)
        if exclude_recording_id is not None:
            _ids(exclude_recording_id)
        if component not in ("acoustic", "pitch_class") or type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError("Invalid retrieval request")
        _validate_descriptor(query)
        vector = query.acoustic_vector if component == "acoustic" else query.pitch_vector
        if vector is None:
            raise DescriptorError("Insufficient retrieval evidence")
        with self._engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT * FROM echograph.search_retrieval_vectors(
                    :principal, :workspace, :component, CAST(:query AS real[]),
                    :limit, :exclude)
            """), {
                "principal": principal_id, "workspace": workspace_id, "component": component,
                "query": list(vector), "limit": limit, "exclude": exclude_recording_id,
            }).mappings().all()
        return [dict(row) for row in rows]
