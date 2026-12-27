"""Persistent private recording metadata; callers must authenticate first.

Object storage is a separate service boundary. This store only registers a
validated, already-persisted immutable object. Database failure does not imply
safe object deletion (commit outcome may be ambiguous).
"""
from hashlib import blake2b
import math
import re
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .media_validation import (
    AudioValidation, UploadMetadata, MAX_FILE_BYTES, MAX_DURATION_SECONDS,
    MAX_SAMPLE_RATE, MAX_CHANNELS, validate_upload_metadata,
)
from .recording_contract import (
    DuplicateRecording,
    MAX_GLOBAL_RECORDINGS, MAX_GLOBAL_RECORDING_BYTES,
    MAX_RECORDING_OFFSET, MAX_RECORDING_PAGE_SIZE,
    MAX_WORKSPACE_RECORDINGS, MAX_WORKSPACE_RECORDING_BYTES,
    RecordingAccessDenied, RecordingQuotaExceeded,
)
from .workspace_policy import Action, Membership, Role, permits


# Global serialization protects deployment-wide allocation across processes.
# Global lock is always acquired before the per-workspace lock. Future
# membership and recording mutation workflows must coordinate workspace locks.
def _lock_key(namespace: bytes, payload: bytes = b"") -> int:
    return int.from_bytes(blake2b(payload, person=namespace, digest_size=8).digest(),
                          byteorder="big", signed=True)


_GLOBAL_LOCK = _lock_key(b"eg-record-global")
_CODECS = frozenset({"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"})
_SAFE_FIELDS = ("id", "workspace_id", "filename", "title", "content_type",
                "size_bytes", "duration_seconds", "sample_rate", "channels",
                "codec", "format", "created_at")
_SAFE_COLUMNS = ", ".join(_SAFE_FIELDS)

# The decision and insert use one PostgreSQL statement snapshot, with all
# recording creates serialized via the two locks. The unauthorized branch
# never returns an existing row, duplicate status or allocation state.
_CREATE_SQL = text(f"""
WITH allowed AS MATERIALIZED (
    SELECT user_id
    FROM echograph.workspace_memberships
    WHERE workspace_id=:workspace_id AND user_id=:principal_id AND active
      AND role IN ('owner', 'editor', 'contributor')
),
allocations AS (
    SELECT count(*) AS total_count,
           coalesce(sum(size_bytes), 0) AS total_bytes,
           count(*) FILTER (WHERE workspace_id=:workspace_id) AS workspace_count,
           coalesce(sum(size_bytes) FILTER (WHERE workspace_id=:workspace_id), 0) AS workspace_bytes,
           coalesce(bool_or(workspace_id=:workspace_id AND sha256_hex=:sha256_hex), false) AS duplicate
    FROM echograph.recording_allocations
    WHERE EXISTS (SELECT 1 FROM allowed)
),
decision AS (
    SELECT CASE
        WHEN NOT EXISTS (SELECT 1 FROM allowed) THEN 'denied'
        WHEN duplicate THEN 'duplicate'
        WHEN workspace_count >= :max_workspace_count
          OR workspace_bytes + :size_bytes > :max_workspace_bytes
          OR total_count >= :max_global_count
          OR total_bytes + :size_bytes > :max_global_bytes THEN 'quota'
        ELSE 'create'
    END AS outcome
    FROM allocations
),
created AS (
    INSERT INTO echograph.recordings (
        id, workspace_id, uploader_id, object_key, filename, title, content_type,
        rights_attested, size_bytes, sha256_hex, duration_seconds,
        sample_rate, channels, codec, format
    )
    SELECT :recording_id, :workspace_id, :principal_id, :object_key,
        :filename, :title, :content_type, true, :size_bytes, :sha256_hex,
        :duration_seconds, :sample_rate, :channels, :codec, :format
    FROM decision WHERE outcome='create'
    RETURNING {_SAFE_COLUMNS}
)
SELECT decision.outcome, created.*
FROM decision LEFT JOIN created ON true
""")


def _require_ids(*values: UUID) -> None:
    if not all(isinstance(value, UUID) for value in values):
        raise ValueError("Invalid recording identifier")


def _safe_row(row) -> dict:
    return {field: row[field] for field in _SAFE_FIELDS}


def _membership(conn, principal_id: UUID, workspace_id: UUID) -> Membership | None:
    row = conn.execute(text("""
        SELECT role, active FROM echograph.workspace_memberships
        WHERE workspace_id=:workspace_id AND user_id=:principal_id
    """), {"workspace_id": workspace_id, "principal_id": principal_id}).one_or_none()
    if row is None:
        return None
    try:
        return Membership(principal_id, workspace_id, Role(row.role), row.active)
    except (TypeError, ValueError):
        return None


def _validate_input(metadata: UploadMetadata, validated: AudioValidation) -> UploadMetadata:
    # The caller must run actual decode validation, not accept a client's
    # supplied digest/technical metadata. This check also prevents accidental
    # bad internal values and enforces the same current PCM WAV profile.
    if not isinstance(metadata, UploadMetadata) or not isinstance(validated, AudioValidation):
        raise ValueError("Invalid recording metadata")
    metadata = validate_upload_metadata(
        filename=metadata.filename, content_type=metadata.content_type,
        title=metadata.title, authorized=metadata.authorized,
    )
    if (
        type(validated.size_bytes) is not int or not 0 < validated.size_bytes <= MAX_FILE_BYTES
        or not isinstance(validated.sha256_hex, str)
        or re.fullmatch(r"[0-9a-f]{64}", validated.sha256_hex) is None
        or type(validated.duration_seconds) not in (float, int)
        or not math.isfinite(validated.duration_seconds)
        or not 0 < validated.duration_seconds <= MAX_DURATION_SECONDS
        or type(validated.sample_rate) is not int or not 8000 <= validated.sample_rate <= MAX_SAMPLE_RATE
        or type(validated.channels) is not int or not 1 <= validated.channels <= MAX_CHANNELS
        or not isinstance(validated.codec, str) or validated.codec not in _CODECS
        or validated.format != "wav"
    ):
        raise ValueError("Invalid recording validation")
    return metadata


class RecordingStore:
    def __init__(self, engine: Engine):
        self._engine = engine

    def can_upload(self, principal_id: UUID, workspace_id: UUID) -> bool:
        _require_ids(principal_id, workspace_id)
        with self._engine.connect() as conn:
            return permits(principal_id, workspace_id,
                           _membership(conn, principal_id, workspace_id), Action.ADD_RECORDING)

    def create_recording(
        self, principal_id: UUID, workspace_id: UUID, metadata: UploadMetadata,
        validated: AudioValidation, object_key: UUID,
    ) -> dict:
        _require_ids(principal_id, workspace_id, object_key)
        metadata = _validate_input(metadata, validated)
        recording_id = uuid4()
        values = {
            "recording_id": recording_id, "workspace_id": workspace_id,
            "principal_id": principal_id, "object_key": object_key,
            "filename": metadata.filename, "title": metadata.title,
            "content_type": metadata.content_type, "size_bytes": validated.size_bytes,
            "sha256_hex": validated.sha256_hex, "duration_seconds": validated.duration_seconds,
            "sample_rate": validated.sample_rate, "channels": validated.channels,
            "codec": validated.codec, "format": validated.format,
            "max_workspace_count": MAX_WORKSPACE_RECORDINGS,
            "max_workspace_bytes": MAX_WORKSPACE_RECORDING_BYTES,
            "max_global_count": MAX_GLOBAL_RECORDINGS,
            "max_global_bytes": MAX_GLOBAL_RECORDING_BYTES,
        }
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="READ COMMITTED")
            with conn.begin():
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                # Reject unauthorized attempts before acquiring the global lock.
                if not permits(principal_id, workspace_id,
                               _membership(conn, principal_id, workspace_id), Action.ADD_RECORDING):
                    raise RecordingAccessDenied("Recording access denied")
                for key in (_GLOBAL_LOCK, _lock_key(b"eg-record-space", workspace_id.bytes)):
                    conn.execute(text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
                                 {"key": key})
                row = conn.execute(_CREATE_SQL, values).mappings().one()
                match row["outcome"]:
                    case "denied":
                        raise RecordingAccessDenied("Recording access denied")
                    case "duplicate":
                        raise DuplicateRecording("Recording already exists")
                    case "quota":
                        raise RecordingQuotaExceeded("Recording allocation limit reached")
                    case "create":
                        result = _safe_row(row)
                    case _:
                        raise RuntimeError("Unexpected recording allocation outcome")
        return result

    def list_recordings(
        self, principal_id: UUID, workspace_id: UUID, *,
        limit: int = MAX_RECORDING_PAGE_SIZE, offset: int = 0,
    ) -> list[dict] | None:
        _require_ids(principal_id, workspace_id)
        if type(limit) is not int or not 1 <= limit <= MAX_RECORDING_PAGE_SIZE:
            raise ValueError("Invalid recording page size")
        if type(offset) is not int or not 0 <= offset <= MAX_RECORDING_OFFSET:
            raise ValueError("Invalid recording page offset")
        with self._engine.connect() as conn:
            # Membership and list are read against the same database snapshot.
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                if not permits(principal_id, workspace_id,
                               _membership(conn, principal_id, workspace_id), Action.READ):
                    return None
                result = conn.execute(text(f"""
                    SELECT {_SAFE_COLUMNS} FROM echograph.recordings
                    WHERE workspace_id=:workspace_id
                    ORDER BY created_at, id LIMIT :limit OFFSET :offset
                """), {"workspace_id": workspace_id, "limit": limit, "offset": offset})
                return [_safe_row(row) for row in result.mappings()]
