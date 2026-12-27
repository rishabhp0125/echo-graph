"""Pure hydration and ranking boundary for already-authorized analysis results.

No SQL, file access, audio, authorization decisions or index writes. Callers
must enforce current workspace and resource permissions before obtaining any
payload or candidate. The strict v1 payload contract is the JSONB object
written by result_store.serialize_result, not external client input.
"""
from dataclasses import dataclass
from math import isfinite
from uuid import UUID

from .audio_features import AudioFeatures, AcousticStats, AcousticWindow
from .pitch_analysis import PitchAnalysis, PitchFrame, TonicHint, MAX_SECONDS
from .retrieval_features import (
    DescriptorDistance, DescriptorError, RetrievalDescriptor,
    compare_descriptors, derive_descriptor,
)


MAX_CANDIDATES = 100
MAX_RESULTS = 20
_FRAME_REASONS = (
    "low_ac_energy", "clipping", "nonstationary_energy", "weak_periodicity",
    "outside_supported_range",
)
_TONIC_REASONS = (
    "insufficient_periodic_observations", "insufficient_class_evidence",
    "insufficient_class_diversity", "ambiguous_class_evidence",
)
_MAX_FRAMES = 600


def _invalid() -> DescriptorError:
    return DescriptorError("Invalid analysis result or ranking input")


def _object(value, *keys) -> dict:
    # Exact keys; no extra metadata, arbitrary diagnostic text or audio data.
    if type(value) is not dict or len(value) != len(keys) or set(value) != set(keys):
        raise _invalid()
    return value


def _array(value, low, high) -> list:
    if type(value) is not list or not low <= len(value) <= high:
        raise _invalid()
    return value


def _integer(value, low, high) -> bool:
    return type(value) is int and low <= value <= high


def _number(value, low, high) -> bool:
    # Range check precedes isfinite to avoid overflow on absurdly large ints.
    return type(value) in (int, float) and low <= value <= high and isfinite(value)


def _stats(value) -> AcousticStats:
    obj = _object(value, "rms", "peak", "silence_fraction")
    if not all(_number(obj[key], 0, 1) for key in obj):
        raise _invalid()
    return AcousticStats(obj["rms"], obj["peak"], obj["silence_fraction"])


def _acoustic(value) -> AudioFeatures:
    obj = _object(value, "version", "sample_rate", "sample_count",
                  "duration_seconds", "overall", "windows")
    windows = []
    for item in _array(obj["windows"], 1, MAX_SECONDS):
        window = _object(item, "start_sample", "end_sample", "start_seconds",
                         "end_seconds", "stats")
        windows.append(AcousticWindow(
            window["start_sample"], window["end_sample"], window["start_seconds"],
            window["end_seconds"], _stats(window["stats"]),
        ))
    # Exact versions, coordinates, bounds and numeric types are validated
    # centrally by derive_descriptor after reconstruction.
    return AudioFeatures(obj["version"], obj["sample_rate"], obj["sample_count"],
                         obj["duration_seconds"], _stats(obj["overall"]), tuple(windows))


def _pitch(value) -> PitchAnalysis:
    obj = _object(value, "version", "sample_rate", "sample_count", "frame_samples",
                  "hop_samples", "frames", "tonic_hint", "tonic_reason", "reason")
    frames = []
    voiced = 0
    for item in _array(obj["frames"], 0, _MAX_FRAMES):
        frame = _object(item, "start_sample", "end_sample", "pitch_hz",
                        "periodicity", "reason")
        if frame["pitch_hz"] is None:
            if frame["periodicity"] is not None or frame["reason"] not in _FRAME_REASONS:
                raise _invalid()
        else:
            voiced += 1
            if frame["reason"] is not None:
                raise _invalid()
        frames.append(PitchFrame(
            frame["start_sample"], frame["end_sample"], frame["pitch_hz"],
            frame["periodicity"], frame["reason"],
        ))
    if obj["reason"] != (None if frames else "recording_too_short"):
        raise _invalid()
    # The retrieval descriptor never uses the tonic hint. Still validate its
    # strict shape and allowed scalar evidence to prevent silently accepting
    # an unfamiliar/corrupt payload.
    hint_obj = obj["tonic_hint"]
    hint = None
    if hint_obj is None:
        if obj["tonic_reason"] not in _TONIC_REASONS:
            raise _invalid()
    else:
        h = _object(hint_obj, "pitch_class", "supporting_frames", "eligible_frames",
                    "share", "margin")
        if (
            obj["tonic_reason"] is not None
            or not _integer(h["pitch_class"], 0, 11)
            or not _integer(h["eligible_frames"], 12, voiced)
            or not _integer(h["supporting_frames"], 1, h["eligible_frames"])
            or not _number(h["share"], 0.4, 1)
            or not _number(h["margin"], 0.15, 1)
        ):
            raise _invalid()
        hint = TonicHint(h["pitch_class"], h["supporting_frames"],
                         h["eligible_frames"], h["share"], h["margin"])
    return PitchAnalysis(
        obj["version"], obj["sample_rate"], obj["sample_count"], obj["frame_samples"],
        obj["hop_samples"], tuple(frames), hint, obj["tonic_reason"], obj["reason"],
    )


def descriptor_from_result(payload: dict) -> RetrievalDescriptor:
    """Hydrate a compact descriptor from a granted v1 analysis JSONB payload.

    Accept only exactly the result payload keys, not the outer DB row. The
    caller verifies row schema_version and permission. Nested structures are
    strictly enumerated and bounded before traversal, then type/range/timing
    checks in derive_descriptor enforce analysis compatibility.
    """
    result = _object(payload, "acoustic", "pitch")
    return derive_descriptor(_acoustic(result["acoustic"]), _pitch(result["pitch"]))


@dataclass(frozen=True, repr=False)
class CandidateDescriptor:
    recording_id: UUID
    descriptor: RetrievalDescriptor


@dataclass(frozen=True, repr=False)
class RankedCandidate:
    recording_id: UUID
    selected_distance: float
    evidence: DescriptorDistance


def rank_authorized_candidates(
    query: RetrievalDescriptor,
    candidates: tuple[CandidateDescriptor, ...], *,
    component: str = "acoustic",
    limit: int = MAX_RESULTS,
    transposition_invariant: bool = False,
) -> tuple[RankedCandidate, ...]:
    """Exact bounded ranking of one explicit component, not inferred relevance.

    The caller has already filtered all candidates to current authorized
    resources. A candidate without the selected evidence is omitted, not
    assigned an artificial distance. Ties sort by UUID for determinism.
    Empty results can mean unavailable evidence, not a measured lack of
    musical matches. No claim of indexed retrieval, melody or confidence.
    """
    if (
        type(candidates) is not tuple or len(candidates) > MAX_CANDIDATES
        or component not in ("acoustic", "pitch_class")
        or not _integer(limit, 1, MAX_RESULTS)
        or type(transposition_invariant) is not bool
    ):
        raise _invalid()
    # Validate even an empty candidate request.
    compare_descriptors(query, query, transposition_invariant=transposition_invariant)
    seen = set()
    ranked = []
    for candidate in candidates:
        if (
            not isinstance(candidate, CandidateDescriptor)
            or not isinstance(candidate.recording_id, UUID)
            or candidate.recording_id in seen
        ):
            raise _invalid()
        seen.add(candidate.recording_id)
        evidence = compare_descriptors(
            query, candidate.descriptor, transposition_invariant=transposition_invariant,
        )
        distance = (evidence.acoustic_distance if component == "acoustic"
                    else evidence.pitch_class_distance)
        if distance is not None:
            ranked.append(RankedCandidate(candidate.recording_id, distance, evidence))
    ranked.sort(key=lambda result: (result.selected_distance, result.recording_id.int))
    return tuple(ranked[:limit])
