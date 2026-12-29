"""Bounded internal alignment of already-authorized, measured analysis evidence.

No audio access, musical-note output, reconstruction, authorization decisions,
or calibrated similarity claims. Callers must enforce current workspace and
resource permissions before reading either analysis and before publishing any
derived result. The sparse monophonic v1 observations support a conservative
local *absolute-pitch* correspondence baseline only, not general melodic
alignment, tempo estimation, transposition invariance or a musical diff.
"""
from dataclasses import dataclass
from math import isfinite, log2

from .pitch_analysis import (
    FRAME_SAMPLES, HOP_SAMPLES, MAX_HZ, MAX_SECONDS, MIN_HZ, PITCH_VERSION,
    SAMPLE_RATE, PitchAnalysis, PitchFrame,
)
from .retrieval_index_contract import _pitch, descriptor_from_result

ALIGNMENT_VERSION = "sparse-pitch-local-v1"
MAX_FRAMES = MAX_SECONDS * SAMPLE_RATE // HOP_SAMPLES
_MIN_MATCHES = 8
_MAX_MATCH_CENTS = 50.0
_MATCH = 2
_MISMATCH = -3
_GAP = -2
_MIN_COVERAGE = 0.8
_AMBIGUITY_RATIO = 0.9
_FRAME_REASONS = frozenset((
    "low_ac_energy", "clipping", "nonstationary_energy", "weak_periodicity",
    "outside_supported_range",
))


class AlignmentError(ValueError):
    """Generic validation error; never include source data."""


@dataclass(frozen=True)
class TimeSpan:
    start_seconds: float
    end_seconds: float


@dataclass(frozen=True)
class AlignmentResult:
    version: str
    status: str  # "aligned" is numerical correspondence only; "abstained"
    reason: str | None
    source_span: TimeSpan | None = None
    candidate_span: TimeSpan | None = None
    matched_observations: int = 0
    source_coverage: float | None = None
    candidate_coverage: float | None = None
    pitch_error_cents: float | None = None
    unmatched_source_before: TimeSpan | None = None
    unmatched_source_after: TimeSpan | None = None
    unmatched_candidate_before: TimeSpan | None = None
    unmatched_candidate_after: TimeSpan | None = None
    limitations: tuple[str, ...] = (
        "sparse_monophonic_observations",
        "absolute_pitch_only",
        "unobserved_audio_not_compared",
        "heuristic_evidence_not_calibrated_confidence",
        "outside_aligned_span_not_proven_structural_change",
    )


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high and isfinite(value)


def _observations(pitch: PitchAnalysis) -> tuple[float | None, ...]:
    # Validate independent of descriptor construction so misuse of the direct
    # evidence entry point fails closed. Nothing is emitted from this helper.
    if (
        not isinstance(pitch, PitchAnalysis)
        or pitch.version != PITCH_VERSION
        or type(pitch.sample_rate) is not int or pitch.sample_rate != SAMPLE_RATE
        or type(pitch.sample_count) is not int
        or not 0 < pitch.sample_count <= MAX_SECONDS * SAMPLE_RATE
        or type(pitch.frame_samples) is not int or pitch.frame_samples != FRAME_SAMPLES
        or type(pitch.hop_samples) is not int or pitch.hop_samples != HOP_SAMPLES
        or type(pitch.frames) is not tuple
        or len(pitch.frames) > MAX_FRAMES
        or len(pitch.frames) != max(0, (pitch.sample_count - FRAME_SAMPLES) // HOP_SAMPLES + 1)
        or pitch.reason != (None if pitch.frames else "recording_too_short")
    ):
        raise AlignmentError("Invalid pitch evidence")
    values = []
    for i, frame in enumerate(pitch.frames):
        if (
            not isinstance(frame, PitchFrame)
            or type(frame.start_sample) is not int or frame.start_sample != i * HOP_SAMPLES
            or type(frame.end_sample) is not int
            or frame.end_sample != frame.start_sample + FRAME_SAMPLES
        ):
            raise AlignmentError("Invalid pitch evidence")
        if frame.pitch_hz is None:
            if frame.periodicity is not None or type(frame.reason) is not str or frame.reason not in _FRAME_REASONS:
                raise AlignmentError("Invalid pitch evidence")
            values.append(None)
        else:
            if (
                not _number(frame.pitch_hz, MIN_HZ, MAX_HZ)
                or not _number(frame.periodicity, 0.85, 1)
                or frame.reason is not None
            ):
                raise AlignmentError("Invalid pitch evidence")
            # Internal absolute log-frequency only; no quantized pitch or
            # sequence leaves the module. No equal-temperament approximation.
            values.append(1200 * log2(frame.pitch_hz / MIN_HZ))
    return tuple(values)


def _matches(left, right):
    return left is not None and right is not None and abs(left - right) <= _MAX_MATCH_CENTS


def _diverse(values):
    # Heuristic sufficient variation, not a finding about key/tonic or notes.
    # Require three observations separated by >= 100 cents (greedy on sorted
    # measured frequencies). Stationary or two-level calibration cannot pass.
    distinct = []
    for value in sorted(v for v in values if v is not None):
        if not distinct or value - distinct[-1] >= 100:
            distinct.append(value)
            if len(distinct) >= 3:
                return True
    return False


def has_sufficient_pitch_observations(pitch: PitchAnalysis) -> bool:
    """Check the same absolute-pitch evidence prerequisites as alignment.

    Do not require an equal-tempered pitch-class histogram: the local
    correspondence baseline operates on measured absolute frequencies.
    """
    values = _observations(pitch)
    return sum(v is not None for v in values) >= _MIN_MATCHES and _diverse(values)


def _local(left, right, *, trace=False):
    """Smith-Waterman with O(m*n) bounded work and byte-sized traceback.

    Tie-breaks prefer diagonal, then up, then left and earliest end. Scores
    never encode pitch data. Only traceback indices are retained internally.
    """
    n, m = len(left), len(right)
    prev = [0] * (m + 1)
    directions = [bytearray(m + 1) for _ in range(n + 1)] if trace else None
    best, end_i, end_j = 0, 0, 0
    for i, a in enumerate(left, 1):
        curr = [0] * (m + 1)
        for j, b in enumerate(right, 1):
            diag = prev[j - 1] + (_MATCH if _matches(a, b) else _MISMATCH)
            up, across = prev[j] + _GAP, curr[j - 1] + _GAP
            score, direction = 0, 0
            for choice, d in ((diag, 1), (up, 2), (across, 3)):
                if choice > score:
                    score, direction = choice, d
            curr[j] = score
            if directions is not None:
                directions[i][j] = direction
            if score > best:
                best, end_i, end_j = score, i, j
        prev = curr
    if directions is None:
        return best
    i, j = end_i, end_j
    pairs = []
    while directions[i][j]:
        d = directions[i][j]
        if d == 1:
            if _matches(left[i - 1], right[j - 1]):
                pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif d == 2:
            i -= 1
        else:
            j -= 1
    return best, (i, end_i), (j, end_j), tuple(reversed(pairs))


def _abstain(reason):
    return AlignmentResult(ALIGNMENT_VERSION, "abstained", reason)


def _span(pitch, start, end):
    return TimeSpan(pitch.frames[start].start_sample / SAMPLE_RATE,
                    pitch.frames[end - 1].end_sample / SAMPLE_RATE)


def _outside(pitch, span):
    duration = pitch.sample_count / SAMPLE_RATE
    before = TimeSpan(0.0, span.start_seconds) if span.start_seconds > 0 else None
    after = TimeSpan(span.end_seconds, duration) if span.end_seconds < duration else None
    return before, after


def align_pitch_evidence(source: PitchAnalysis, candidate: PitchAnalysis) -> AlignmentResult:
    """Compute one local numerical correspondence or explicit abstention.

    A maximum of 600x600 cells per pass; ambiguity checks use four disjoint
    subsequences whose aggregate work is no more than two more full passes.
    Missing/weak frames are never counted as matches. No implied similarity
    probability, relative tempo, polyphony, or precision finer than the
    source observations. Thresholds are provisional heuristic guardrails,
    not validated musical accuracy metrics.
    """
    left, right = _observations(source), _observations(candidate)
    if min(sum(v is not None for v in left), sum(v is not None for v in right)) < _MIN_MATCHES:
        return _abstain("insufficient_periodic_observations")
    if not _diverse(left) or not _diverse(right):
        return _abstain("insufficient_pitch_variation")

    score, (a0, a1), (b0, b1), pairs = _local(left, right, trace=True)
    if len(pairs) < _MIN_MATCHES:
        return _abstain("insufficient_correspondence")
    # Score includes the gap/mismatch costs; matched observations must cover
    # most frame positions in both proposed spans. Internal gaps aren't
    # mislabeled as confirmed structural differences.
    coverage_left = len(pairs) / (a1 - a0)
    coverage_right = len(pairs) / (b1 - b0)
    if min(coverage_left, coverage_right) < _MIN_COVERAGE:
        return _abstain("weak_span_coverage")
    if not _diverse(left[i] for i, _ in pairs) or not _diverse(right[j] for _, j in pairs):
        return _abstain("insufficient_matched_pitch_variation")

    # If a materially separate occurrence yields comparable evidence, we
    # cannot establish a unique aligned passage. Do not silently pick one.
    alternates = (
        _local(left[:a0], right),
        _local(left[a1:], right),
        _local(left, right[:b0]),
        _local(left, right[b1:]),
    )
    if max(alternates) >= score * _AMBIGUITY_RATIO:
        return _abstain("ambiguous_repeated_correspondence")

    source_span = _span(source, a0, a1)
    candidate_span = _span(candidate, b0, b1)
    source_before, source_after = _outside(source, source_span)
    candidate_before, candidate_after = _outside(candidate, candidate_span)
    error = sum(abs(left[i] - right[j]) for i, j in pairs) / len(pairs)
    return AlignmentResult(
        ALIGNMENT_VERSION, "aligned", None,
        source_span, candidate_span, len(pairs),
        coverage_left, coverage_right, error,
        source_before, source_after, candidate_before, candidate_after,
    )


def align_authorized_results(source_payload: dict, candidate_payload: dict) -> AlignmentResult:
    """Strictly hydrate the existing trusted v1 payload (not an HTTP input).

    Caller must check the outer row version and permissions. Existing strict
    descriptor hydration validates both acoustic and pitch coordinates. Very
    quiet/unusable results abstain rather than deriving misleading matches.
    """
    source = descriptor_from_result(source_payload)
    candidate = descriptor_from_result(candidate_payload)
    if source.acoustic_vector is None or candidate.acoustic_vector is None:
        return _abstain("insufficient_acoustic_evidence")
    return align_pitch_evidence(_pitch(source_payload["pitch"]), _pitch(candidate_payload["pitch"]))
