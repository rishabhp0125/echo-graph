"""Compact, deterministic descriptor baseline for authorized analysis evidence.

Internal pure functions only: callers authorize both recordings and obtain
trusted versioned analysis from the same decode before deriving descriptors.
No raw samples, frame-level pitches, identifiers, timestamps, storage,
index access, reconstruction or calibrated musical similarity claims.
"""
from dataclasses import dataclass
from math import isfinite, log2, sqrt

from .audio_features import (
    FEATURE_VERSION, HOP_SECONDS, WINDOW_SECONDS, AcousticStats,
    AcousticWindow, AudioFeatures,
)
from .pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, MAX_HZ, MAX_SECONDS, MIN_HZ,
    PITCH_VERSION, SAMPLE_RATE, PitchAnalysis, PitchFrame,
)


DESCRIPTOR_VERSION = "acoustic-pitch-class-v1"
ACOUSTIC_DIMENSIONS = (
    "overall_rms", "overall_peak", "overall_silence_fraction",
    "mean_window_rms", "window_rms_stddev",
    "mean_window_silence_fraction", "window_silence_fraction_stddev",
)
PITCH_DIMENSIONS = 12
# Heuristic evidence floors, deliberately not empirically validated thresholds.
_MAX_SILENCE = 0.95
_MIN_CLASS_FRAMES = 6
_MIN_CLASS_COVERAGE = 0.25
_MIN_PERIODICITY = 0.85
_MAX_BIN_OFFSET = 0.35
_MAX_FRAMES = MAX_SECONDS * SAMPLE_RATE // HOP_SAMPLES


class DescriptorError(ValueError):
    """Generic non-identifying validation error."""


@dataclass(frozen=True, repr=False)
class RetrievalDescriptor:
    version: str
    acoustic_vector: tuple[float, ...] | None
    acoustic_reason: str | None
    pitch_vector: tuple[float, ...] | None
    pitch_reason: str | None
    eligible_pitch_frames: int
    total_pitch_frames: int


@dataclass(frozen=True, repr=False)
class DescriptorDistance:
    version: str
    acoustic_distance: float | None
    pitch_class_distance: float | None
    # Rotation applied to the candidate histogram to align with query; this
    # does not prove a transposition, tonic or musical match.
    candidate_rotation: int | None


def _invalid() -> DescriptorError:
    return DescriptorError("Invalid or incompatible analysis descriptor")


def _number(value: object, lower: float, upper: float) -> bool:
    return type(value) in (int, float) and lower <= value <= upper and isfinite(value)


def _stats(stats: AcousticStats) -> None:
    if (
        not isinstance(stats, AcousticStats)
        or not all(_number(value, 0, 1) for value in
                   (stats.rms, stats.peak, stats.silence_fraction))
        or stats.rms > stats.peak
    ):
        raise _invalid()


def _mean_std(values: list[float]) -> tuple[float, float]:
    mean = sum(values) / len(values)
    return mean, sqrt(sum((value - mean) ** 2 for value in values) / len(values))


def _acoustic_vector(acoustic: AudioFeatures) -> tuple[float, ...] | None:
    if (
        not isinstance(acoustic, AudioFeatures)
        or acoustic.version != FEATURE_VERSION
        or type(acoustic.sample_rate) is not int or acoustic.sample_rate != SAMPLE_RATE
        or type(acoustic.sample_count) is not int
        or not 0 < acoustic.sample_count <= MAX_SECONDS * SAMPLE_RATE
        or not _number(acoustic.duration_seconds, 0, MAX_SECONDS)
        or acoustic.duration_seconds != acoustic.sample_count / SAMPLE_RATE
        or type(acoustic.windows) is not tuple
        or not 1 <= len(acoustic.windows) <= MAX_SECONDS
    ):
        raise _invalid()
    _stats(acoustic.overall)
    rms, silence = [], []
    end = 0
    for i, window in enumerate(acoustic.windows):
        if end == acoustic.sample_count:
            raise _invalid()
        start = i * HOP_SECONDS * SAMPLE_RATE
        end = min(start + WINDOW_SECONDS * SAMPLE_RATE, acoustic.sample_count)
        if (
            not isinstance(window, AcousticWindow)
            or type(window.start_sample) is not int or window.start_sample != start
            or type(window.end_sample) is not int or window.end_sample != end
            or end <= start
            or not _number(window.start_seconds, 0, MAX_SECONDS)
            or window.start_seconds != start / SAMPLE_RATE
            or not _number(window.end_seconds, 0, MAX_SECONDS)
            or window.end_seconds != end / SAMPLE_RATE
        ):
            raise _invalid()
        _stats(window.stats)
        rms.append(window.stats.rms)
        silence.append(window.stats.silence_fraction)
    if end != acoustic.sample_count:
        raise _invalid()
    if acoustic.overall.silence_fraction >= _MAX_SILENCE:
        return None
    return (
        acoustic.overall.rms, acoustic.overall.peak, acoustic.overall.silence_fraction,
        *_mean_std(rms), *_mean_std(silence),
    )


def _pitch_histogram(
    pitch: PitchAnalysis | None, sample_count: int,
) -> tuple[tuple[float, ...] | None, str | None, int, int]:
    if pitch is None:
        return None, "pitch_not_available", 0, 0
    if (
        not isinstance(pitch, PitchAnalysis)
        or pitch.version != PITCH_VERSION
        or type(pitch.sample_rate) is not int or pitch.sample_rate != SAMPLE_RATE
        or type(pitch.sample_count) is not int or pitch.sample_count != sample_count
        or type(pitch.frame_samples) is not int or pitch.frame_samples != FRAME_SAMPLES
        or type(pitch.hop_samples) is not int or pitch.hop_samples != HOP_SAMPLES
        or type(pitch.frames) is not tuple
        or len(pitch.frames) != max(0, (sample_count - FRAME_SAMPLES) // HOP_SAMPLES + 1)
    ):
        raise _invalid()
    bins = [0] * PITCH_DIMENSIONS
    for i, frame in enumerate(pitch.frames):
        if (
            not isinstance(frame, PitchFrame)
            or type(frame.start_sample) is not int or frame.start_sample != i * HOP_SAMPLES
            or type(frame.end_sample) is not int
            or frame.end_sample != frame.start_sample + FRAME_SAMPLES
        ):
            raise _invalid()
        if frame.pitch_hz is None:
            if frame.periodicity is not None or not isinstance(frame.reason, str) or not frame.reason:
                raise _invalid()
            continue
        if (
            not _number(frame.pitch_hz, MIN_HZ, MAX_HZ)
            or not _number(frame.periodicity, _MIN_PERIODICITY, 1)
            or frame.reason is not None
        ):
            raise _invalid()
        note = 69 + 12 * log2(frame.pitch_hz / 440.0)
        nearest = round(note)
        # Abstain from imposing an equal-tempered class for non-bin pitches.
        if abs(note - nearest) <= _MAX_BIN_OFFSET:
            bins[nearest % PITCH_DIMENSIONS] += 1
    eligible, total = sum(bins), len(pitch.frames)
    if eligible < _MIN_CLASS_FRAMES or eligible < total * _MIN_CLASS_COVERAGE:
        return None, "insufficient_pitch_class_evidence", eligible, total
    # Periodic single-frequency calibration cannot be a musical match signal.
    if sum(count >= 2 for count in bins) < 2:
        return None, "insufficient_pitch_class_diversity", eligible, total
    return tuple(count / eligible for count in bins), None, eligible, total


def derive_descriptor(
    acoustic: AudioFeatures, pitch: PitchAnalysis | None = None,
) -> RetrievalDescriptor:
    """Summarize measured evidence with explicit abstention.

    Window statistics are unweighted over the existing overlapping windows,
    not aligned sections, tempo or perceived loudness. Pitch-class evidence
    is octave-invariant but discards temporal order, microtonal information,
    polyphony and tonic; it is not a melody embedding. Silence suppresses
    both components. No vector is fabricated when evidence is unavailable.
    """
    acoustic_vector = _acoustic_vector(acoustic)
    pitch_vector, pitch_reason, eligible, total = _pitch_histogram(pitch, acoustic.sample_count)
    if acoustic_vector is None:
        pitch_vector, pitch_reason = None, "mostly_silent"
    return RetrievalDescriptor(
        DESCRIPTOR_VERSION, acoustic_vector,
        "mostly_silent" if acoustic_vector is None else None,
        pitch_vector, pitch_reason, eligible, total,
    )


def _validate_descriptor(value: RetrievalDescriptor) -> None:
    if (
        not isinstance(value, RetrievalDescriptor)
        or value.version != DESCRIPTOR_VERSION
        or type(value.total_pitch_frames) is not int
        or type(value.eligible_pitch_frames) is not int
        or not 0 <= value.eligible_pitch_frames <= value.total_pitch_frames <= _MAX_FRAMES
    ):
        raise _invalid()
    acoustic = value.acoustic_vector
    if acoustic is not None:
        if (
            value.acoustic_reason is not None
            or type(acoustic) is not tuple or len(acoustic) != len(ACOUSTIC_DIMENSIONS)
            or not all(_number(number, 0, 1) for number in acoustic)
            or acoustic[0] > acoustic[1] or acoustic[2] >= _MAX_SILENCE
        ):
            raise _invalid()
    elif value.acoustic_reason != "mostly_silent" or value.pitch_vector is not None:
        raise _invalid()
    pitch = value.pitch_vector
    if pitch is not None:
        if (
            value.pitch_reason is not None
            or type(pitch) is not tuple or len(pitch) != PITCH_DIMENSIONS
            or not all(_number(number, 0, 1) for number in pitch)
            or abs(sum(pitch) - 1) > 1e-9
            or value.eligible_pitch_frames < _MIN_CLASS_FRAMES
            or value.eligible_pitch_frames < value.total_pitch_frames * _MIN_CLASS_COVERAGE
            or sum(weight * value.eligible_pitch_frames >= 2 - 1e-9 for weight in pitch) < 2
        ):
            raise _invalid()
    elif value.pitch_reason not in (
        "pitch_not_available", "insufficient_pitch_class_evidence",
        "insufficient_pitch_class_diversity", "mostly_silent",
    ):
        raise _invalid()


def compare_descriptors(
    query: RetrievalDescriptor, candidate: RetrievalDescriptor, *,
    transposition_invariant: bool = False,
) -> DescriptorDistance:
    """Return separate bounded distances (0=equal), or None without evidence.

    Acoustic: mean absolute normalized scalar difference. Pitch: total
    variation distance between class histograms, optionally best circular
    rotation. A tie chooses the lowest rotation; no inferred transposition
    is asserted. Components are not fused or promoted to calibrated scores.
    """
    if type(transposition_invariant) is not bool:
        raise _invalid()
    _validate_descriptor(query)
    _validate_descriptor(candidate)
    acoustic_distance = pitch_distance = rotation = None
    if query.acoustic_vector is not None and candidate.acoustic_vector is not None:
        acoustic_distance = sum(abs(a - b) for a, b in zip(
            query.acoustic_vector, candidate.acoustic_vector,
        )) / len(ACOUSTIC_DIMENSIONS)
    if query.pitch_vector is not None and candidate.pitch_vector is not None:
        count = PITCH_DIMENSIONS if transposition_invariant else 1
        pitch_distance, rotation = min(
            (min(1.0, sum(abs(a - candidate.pitch_vector[(i - shift) % PITCH_DIMENSIONS])
                          for i, a in enumerate(query.pitch_vector)) / 2), shift)
            for shift in range(count)
        )
    return DescriptorDistance(DESCRIPTOR_VERSION, acoustic_distance, pitch_distance, rotation)
