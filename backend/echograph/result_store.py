"""Private durable results. No samples, audio bytes, paths or credentials persist."""
from dataclasses import asdict, dataclass
import json
from math import isfinite
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine

from .audio_features import (
    AudioFeatures, AcousticStats, AcousticWindow, FEATURE_VERSION,
    WINDOW_SECONDS, HOP_SECONDS,
)
from .job_contract import JobLease, MAX_ANALYSIS_ATTEMPTS
from .media_validation import AudioValidation
from .pitch_analysis import (
    PitchAnalysis, PitchFrame, TonicHint, PITCH_VERSION, SAMPLE_RATE,
    FRAME_SAMPLES, HOP_SAMPLES, MAX_SECONDS, MIN_HZ, MAX_HZ,
)

RESULT_VERSION = "analysis-result-v1"
MAX_RESULT_BYTES = 262144
_FRAME_REASONS = frozenset({
    "low_ac_energy", "clipping", "nonstationary_energy", "weak_periodicity",
    "outside_supported_range",
})
_TONIC_REASONS = frozenset({
    "insufficient_periodic_observations", "insufficient_class_evidence",
    "insufficient_class_diversity", "ambiguous_class_evidence",
})


@dataclass(frozen=True, slots=True, repr=False)
class AnalysisInput:
    """Server-only leased object identity and validated immutable metadata."""
    object_key: UUID
    validation: AudioValidation


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _number(value, low, high):
    return type(value) in (int, float) and isfinite(value) and low <= value <= high


def _stats(value):
    return isinstance(value, AcousticStats) and all(
        _number(v, 0, 1) for v in (value.rms, value.peak, value.silence_fraction)
    )


def serialize_result(acoustic: AudioFeatures, pitch: PitchAnalysis) -> str:
    """Allow only known versioned evidence and bounded coordinate arrays.

    This checks shape and finiteness, not musical accuracy. Do not accept
    caller-supplied JSON or expose this method as an HTTP write endpoint.
    """
    if not isinstance(acoustic, AudioFeatures) or not isinstance(pitch, PitchAnalysis):
        raise ValueError("Invalid analysis result")
    n = acoustic.sample_count
    rate = SAMPLE_RATE
    if (
        acoustic.version != FEATURE_VERSION or pitch.version != PITCH_VERSION
        or acoustic.sample_rate != rate or pitch.sample_rate != rate
        or not _integer(n, 1, rate * MAX_SECONDS) or pitch.sample_count != n
        or not _number(acoustic.duration_seconds, 0, MAX_SECONDS)
        or acoustic.duration_seconds != n / rate
        or not _stats(acoustic.overall)
        or type(acoustic.windows) is not tuple or not 1 <= len(acoustic.windows) <= MAX_SECONDS
        or pitch.frame_samples != FRAME_SAMPLES or pitch.hop_samples != HOP_SAMPLES
        or type(pitch.frames) is not tuple or len(pitch.frames) > 600
    ):
        raise ValueError("Invalid analysis result")
    # Exact expected segmentation prevents missing or inconsistent coordinates.
    expected_windows = max(1, (max(0, n - WINDOW_SECONDS * rate) + HOP_SECONDS * rate - 1)
                           // (HOP_SECONDS * rate) + 1)
    if len(acoustic.windows) != expected_windows:
        raise ValueError("Invalid analysis result")
    for i, w in enumerate(acoustic.windows):
        start = i * HOP_SECONDS * rate
        end = min(n, start + WINDOW_SECONDS * rate)
        if (
            not isinstance(w, AcousticWindow) or w.start_sample != start or w.end_sample != end
            or w.start_seconds != start / rate or w.end_seconds != end / rate or not _stats(w.stats)
        ):
            raise ValueError("Invalid analysis result")
    expected_frames = max(0, (n - FRAME_SAMPLES) // HOP_SAMPLES + 1)
    if len(pitch.frames) != expected_frames or pitch.reason != (
        None if expected_frames else "recording_too_short"
    ):
        raise ValueError("Invalid analysis result")
    voiced = 0
    for i, f in enumerate(pitch.frames):
        if (
            not isinstance(f, PitchFrame) or f.start_sample != i * HOP_SAMPLES
            or f.end_sample != f.start_sample + FRAME_SAMPLES
        ):
            raise ValueError("Invalid analysis result")
        if f.pitch_hz is None:
            if f.periodicity is not None or f.reason not in _FRAME_REASONS:
                raise ValueError("Invalid analysis result")
        else:
            voiced += 1
            if not _number(f.pitch_hz, MIN_HZ, MAX_HZ) or not _number(f.periodicity, 0, 1) or f.reason is not None:
                raise ValueError("Invalid analysis result")
    hint = pitch.tonic_hint
    if hint is None:
        if pitch.tonic_reason not in _TONIC_REASONS:
            raise ValueError("Invalid analysis result")
    elif (
        not isinstance(hint, TonicHint) or pitch.tonic_reason is not None
        or not _integer(hint.pitch_class, 0, 11)
        or not _integer(hint.eligible_frames, 12, voiced)
        or not _integer(hint.supporting_frames, 1, hint.eligible_frames)
        or not _number(hint.share, 0.4, 1) or not _number(hint.margin, 0.15, 1)
    ):
        raise ValueError("Invalid analysis result")
    encoded = json.dumps({"acoustic": asdict(acoustic), "pitch": asdict(pitch)},
                         allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
        raise ValueError("Analysis result exceeds limit")
    return encoded


def _lease_values(lease: JobLease) -> dict:
    if not isinstance(lease, JobLease) or not all(
        isinstance(value, UUID) for value in (lease.id, lease.workspace_id, lease.recording_id, lease.token)
    ) or not _integer(lease.attempt, 1, MAX_ANALYSIS_ATTEMPTS):
        raise ValueError("Invalid analysis lease")
    return dict(job=lease.id, workspace=lease.workspace_id, recording=lease.recording_id,
                token=lease.token, attempt=lease.attempt)


class WorkerResultStore:
    """Separate privileged worker role, access limited to fenced operations."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def get_input(self, lease: JobLease) -> AnalysisInput | None:
        with self._engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM echograph.worker_analysis_input(
                    :job, :workspace, :recording, :token, :attempt)
            """), _lease_values(lease)).mappings().one_or_none()
        if row is None:
            return None
        return AnalysisInput(row["object_key"], AudioValidation(
            row["size_bytes"], row["sha256_hex"], row["duration_seconds"], row["sample_rate"],
            row["channels"], row["codec"], row["format"],
        ))

    def complete(self, lease: JobLease, acoustic: AudioFeatures, pitch: PitchAnalysis) -> bool:
        values = _lease_values(lease)
        payload = serialize_result(acoustic, pitch)
        with self._engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return bool(conn.execute(text("""
                SELECT echograph.worker_complete_analysis(
                    :job, :workspace, :recording, :token, :attempt, CAST(:payload AS jsonb))
            """), {**values, "payload": payload}).scalar_one())


class ResultStore:
    """Authorized server-side result access; no lease tokens, keys, or requester."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def get_result(self, principal_id: UUID, workspace_id: UUID, recording_id: UUID) -> dict | None:
        if not all(isinstance(v, UUID) for v in (principal_id, workspace_id, recording_id)):
            raise ValueError("Invalid analysis result scope")
        with self._engine.connect() as conn:
            row = conn.execute(text("""
                SELECT * FROM echograph.read_analysis_result(:principal, :workspace, :recording)
            """), dict(principal=principal_id, workspace=workspace_id, recording=recording_id)).mappings().one_or_none()
            return dict(row) if row else None

    def get_pair(self, principal_id: UUID, workspace_id: UUID, source_id: UUID,
                 candidate_id: UUID) -> tuple[dict, dict] | None:
        """Both authorized rows from one read-only consistent DB snapshot.

        No raw table privileges or unscoped reads. A vanished or inaccessible
        row suppresses the entire pair. Call again before publishing derived
        evidence; never cache this authorization snapshot.
        """
        if not all(isinstance(v, UUID) for v in
                   (principal_id, workspace_id, source_id, candidate_id)) or source_id == candidate_id:
            raise ValueError("Invalid analysis pair scope")
        with self._engine.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                conn.execute(text("SET TRANSACTION READ ONLY"))
                conn.execute(text("SET LOCAL statement_timeout = '5s'"))
                rows = []
                for recording in (source_id, candidate_id):
                    row = conn.execute(text("""
                        SELECT * FROM echograph.read_analysis_result(:principal, :workspace, :recording)
                    """), dict(principal=principal_id, workspace=workspace_id,
                               recording=recording)).mappings().one_or_none()
                    if row is None:
                        return None
                    rows.append(dict(row))
                return rows[0], rows[1]
