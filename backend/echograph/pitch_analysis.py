"""Bounded, analysis-only periodicity baseline for authorized decoded PCM.

Internal worker boundary only: caller must authorize current workspace access,
validate source bytes and decode them with the existing private 8 kHz mono
PCM16 profile. Never accept client-supplied analysis claims. This module does
not fetch, store, play, generate or reconstruct audio.
"""
from array import array
from collections import Counter
from dataclasses import dataclass
from math import log2
import sys


PITCH_VERSION = "periodicity-mono-v1"
SAMPLE_RATE = 8000
MAX_SECONDS = 300
MIN_HZ = 80
MAX_HZ = 800
MIN_LAG = SAMPLE_RATE // MAX_HZ
MAX_LAG = SAMPLE_RATE // MIN_HZ
# Fixed comparison length keeps difference-function work bounded.
COMPARE_SAMPLES = 480
FRAME_SAMPLES = COMPARE_SAMPLES + MAX_LAG + 1
# Sparse independent observations, not a continuous production pitch contour.
HOP_SAMPLES = SAMPLE_RATE // 2
_MIN_RMS_SQUARED = 256 ** 2
_PERIODICITY_THRESHOLD = 0.15
_MAX_CLIPPED_FRACTION = 0.05


class PitchAnalysisError(ValueError):
    """Generic input error safe to handle without logging private samples."""


@dataclass(frozen=True, repr=False)
class PitchFrame:
    start_sample: int
    end_sample: int
    pitch_hz: float | None
    periodicity: float | None
    reason: str | None


@dataclass(frozen=True, repr=False)
class TonicHint:
    """Equal-tempered recurring pitch-class evidence, not proof of a tonic."""

    pitch_class: int  # C = 0, C#/Db = 1, ...; no octave claim
    supporting_frames: int
    eligible_frames: int
    share: float
    margin: float


@dataclass(frozen=True, repr=False)
class PitchAnalysis:
    version: str
    sample_rate: int
    sample_count: int
    frame_samples: int
    hop_samples: int
    frames: tuple[PitchFrame, ...]
    tonic_hint: TonicHint | None
    tonic_reason: str | None
    reason: str | None


def _variance(values: list[int]) -> float:
    n = len(values)
    return max(0.0, sum(x * x for x in values) / n - (sum(values) / n) ** 2)


def _frame(samples: array, start: int) -> PitchFrame:
    values = samples[start:start + FRAME_SAMPLES].tolist()
    end = start + FRAME_SAMPLES

    def abstain(reason: str) -> PitchFrame:
        return PitchFrame(start, end, None, None, reason)

    if _variance(values) < _MIN_RMS_SQUARED:
        return abstain("low_ac_energy")
    if sum(abs(x) >= 32760 for x in values) / FRAME_SAMPLES > _MAX_CLIPPED_FRACTION:
        return abstain("clipping")
    # Strongly isolated impulses or changing energy are not stationary
    # enough for a frame-wide periodicity assumption.
    middle = FRAME_SAMPLES // 2
    halves = (_variance(values[:middle]), _variance(values[middle:]))
    if min(halves) < _MIN_RMS_SQUARED or max(halves) > 4 * min(halves):
        return abstain("nonstationary_energy")

    # YIN-style cumulative mean normalized squared difference. A shorter
    # threshold-qualified local valley is preferred to octave multiples.
    reference = values[:COMPARE_SAMPLES]
    normalized = [1.0]
    cumulative = 0
    for lag in range(1, MAX_LAG + 2):
        shifted = values[lag:lag + COMPARE_SAMPLES]
        difference = sum((x - y) ** 2 for x, y in zip(reference, shifted))
        cumulative += difference
        normalized.append(difference * lag / cumulative if cumulative else 1.0)

    # Reject periods shorter than the supported band instead of accepting a
    # later integer multiple of their period as a lower pitch.
    candidate = next((
        lag for lag in range(2, MAX_LAG + 1)
        if normalized[lag] < _PERIODICITY_THRESHOLD
        and normalized[lag] <= normalized[lag - 1]
        and normalized[lag] < normalized[lag + 1]
    ), None)
    if candidate is None:
        return abstain("weak_periodicity")
    if candidate < MIN_LAG:
        return abstain("outside_supported_range")

    left, center, right = normalized[candidate - 1:candidate + 2]
    denominator = left - 2 * center + right
    delta = 0.5 * (left - right) / denominator if denominator > 0 else 0.0
    # Interpolate only within the neighboring lag bounds.
    period = candidate + max(-0.5, min(0.5, delta))
    hz = SAMPLE_RATE / period
    if not MIN_HZ <= hz <= MAX_HZ:
        return abstain("outside_supported_range")
    # Evidence score only; not a calibrated probability or polyphonic tracker.
    return PitchFrame(start, end, hz, 1.0 - center, None)


def _tonic_evidence(frames: tuple[PitchFrame, ...]) -> tuple[TonicHint | None, str | None]:
    """Require recurring, diverse pitch-class observations; never infer key/raag."""
    voiced = [frame for frame in frames if frame.pitch_hz is not None]
    if (
        len(voiced) < 12 or len(voiced) / max(1, len(frames)) < 0.25
        or voiced[-1].start_sample - voiced[0].start_sample < 5 * SAMPLE_RATE
    ):
        return None, "insufficient_periodic_observations"

    bins: Counter[int] = Counter()
    for frame in voiced:
        # Equal-tempered binning only. Observations too far from a bin center
        # can be meaningful microtonal pitches, but are excluded here rather
        # than forcing a class or claiming a tonic for this baseline.
        midi = 69 + 12 * log2(frame.pitch_hz / 440.0)
        rounded = round(midi)
        if abs(midi - rounded) <= 0.35:
            bins[rounded % 12] += 1
    count = bins.total()
    if count < 12 or count < 0.75 * len(voiced):
        return None, "insufficient_class_evidence"
    # Repeated single pitch (e.g. a stationary test oscillator) alone is not
    # musical tonic evidence. Require at least three recurring classes.
    if sum(value >= 2 for value in bins.values()) < 3:
        return None, "insufficient_class_diversity"
    ranked = bins.most_common()
    klass, top = ranked[0]
    second = ranked[1][1]
    share = top / count
    margin = (top - second) / count
    if share < 0.40 or margin < 0.15:
        return None, "ambiguous_class_evidence"
    return TonicHint(klass, top, count, share, margin), None


def analyze_pitch_pcm(decoded_pcm16: bytes) -> PitchAnalysis:
    """Read private PCM; return bounded measured frame evidence or abstentions.

    The input must already be trusted mono signed 16-bit little-endian PCM at
    8 kHz. No independent rights or media-format validation is performed here.
    Frames are sampled every 0.5 seconds; partial frames are omitted. Tests on
    nonmusical calibration arrays do not establish real recording accuracy.
    The possible tonic_hint is merely equal-tempered pitch-class prominence,
    not a validated tonic, tuning, key, Sa, raag or polyphonic analysis.
    """
    if (
        type(decoded_pcm16) is not bytes or not decoded_pcm16
        or len(decoded_pcm16) % 2
        or len(decoded_pcm16) > MAX_SECONDS * SAMPLE_RATE * 2
    ):
        raise PitchAnalysisError("Invalid decoded pitch input")
    samples = array("h")
    samples.frombytes(decoded_pcm16)
    if sys.byteorder != "little":
        samples.byteswap()
    frames = tuple(
        _frame(samples, start)
        for start in range(0, len(samples) - FRAME_SAMPLES + 1, HOP_SAMPLES)
    )
    tonic_hint, tonic_reason = _tonic_evidence(frames)
    return PitchAnalysis(
        PITCH_VERSION, SAMPLE_RATE, len(samples), FRAME_SAMPLES, HOP_SAMPLES,
        frames, tonic_hint, tonic_reason, None if frames else "recording_too_short",
    )
