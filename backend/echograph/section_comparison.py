"""Section-level comparison of two already-authorized analysis results.

Extends, and does not replace, temporal_alignment's sparse-pitch-local-v1
contract. No audio access, note or contour output, authorization decisions or
calibrated similarity claims. Callers must enforce current permissions before
reading either analysis and again before publishing anything derived here.

A "section" is a passage with enough measured correspondence, not a musical
phrase or form label. Unmatched spans mean "no supported correspondence", not
proof that material was added or removed.
"""
from dataclasses import dataclass
from math import ceil, log2
from statistics import median

from .pitch_analysis import HOP_SAMPLES, SAMPLE_RATE, PitchAnalysis
from .retrieval_index_contract import _pitch, descriptor_from_result
from .section_alignment import (
    DIAGONAL, GAP, HOLD, HOLD_CANDIDATE, HOLD_SOURCE, MATCH, MISMATCH, SKIP_CANDIDATE,
    SKIP_SOURCE, UNOBSERVED, best_path, match_table, matches,
)
from .temporal_alignment import TimeSpan, _diverse, _observations


COMPARISON_VERSION = "sparse-pitch-sections-v1"
MAX_SECTIONS = 8
# Dynamic-programming cells over all passes: fifteen full 600x600 passes,
# three of which measure the chance reference.
MAX_CELLS = 5_400_000
# Also bounds rounds that reject tiny paths without consuming many cells.
MAX_ROUNDS = 24
# A section must beat the chance reference by this factor unless it covers
# nearly all of both inputs.
_CHANCE_MARGIN = 1.5
_NEAR_COMPLETE = 0.9
_NEAR_COMPLETE_AGREEMENT = 0.95
_MIN_MATCHES = 8
_MIN_AGREEMENT = 0.8
_MIN_OBSERVED = 0.6
_MIN_CHANGES = 4
_CHANGE_CENTS = 100.0
_SPLIT_RUN = 3
# Longest partial overlap treated as chance agreement at a section edge.
_EDGE_OVERLAP = 3
_MIN_SCALE_MATCHES = 12
_COMPARABLE_RATIO = 0.9
_HOP_SECONDS = HOP_SAMPLES / SAMPLE_RATE
_LIMITATIONS = (
    "sparse_monophonic_observations",
    "absolute_pitch_only",
    "unobserved_audio_not_compared",
    "heuristic_evidence_not_calibrated_confidence",
    "unmatched_span_not_proven_structural_change",
    "thresholds_not_validated_on_recordings",
)


@dataclass(frozen=True)
class Section:
    source_span: TimeSpan
    candidate_span: TimeSpan
    # matched | repeated_in_candidate | repeated_in_source
    relation: str
    # True when another section claims the same material with comparable
    # evidence: a real repeat and an ambiguous placement are indistinguishable.
    ambiguous: bool
    out_of_order: bool
    evidence_level: str  # "stronger" | "limited"; ordinal, not a probability
    matched_observations: int
    # Evidence score; compare with SectionComparison.chance_reference_score.
    alignment_score: int
    source_coverage: float
    candidate_coverage: float
    agreement: float  # matched / steps where both sides were observed
    mean_pitch_error_cents: float
    median_pitch_error_cents: float
    max_pitch_error_cents: float
    mismatched_steps: int
    unobserved_steps: int
    skipped_source: int
    skipped_candidate: int
    held_steps: int
    offset_seconds: float  # candidate start minus source start
    # Candidate duration per unit of source duration (>1: candidate slower).
    time_scale: float | None
    time_scale_resolution: float | None  # approximate +/- from 0.5 s sampling


@dataclass(frozen=True)
class UnmatchedSpan:
    side: str  # "source" | "candidate"
    span: TimeSpan
    # no_periodic_observations | too_little_evidence | no_supported_correspondence
    reason: str


@dataclass(frozen=True)
class Change:
    # possible_insertion | possible_deletion | possible_substitution
    kind: str
    source_span: TimeSpan | None
    candidate_span: TimeSpan | None


@dataclass(frozen=True)
class SectionComparison:
    version: str
    status: str  # "compared" | "abstained"
    reason: str | None
    sections: tuple[Section, ...] = ()
    unmatched: tuple[UnmatchedSpan, ...] = ()
    changes: tuple[Change, ...] = ()
    source_matched_fraction: float | None = None  # of observed source frames
    candidate_matched_fraction: float | None = None
    minimum_section_matches: int | None = None
    chance_reference_score: int | None = None
    search_truncated: bool = False  # more sections may exist
    limitations: tuple[str, ...] = _LIMITATIONS


@dataclass(frozen=True)
class _Found:
    score: int
    source: range
    candidate: range
    pairs: tuple[tuple[int, int], ...]
    mismatched: int
    unobserved: int
    skipped_source: int
    skipped_candidate: int
    held: int


def _abstain(reason, *, truncated=False, minimum=None, chance=None):
    return SectionComparison(
        COMPARISON_VERSION, "abstained", reason,
        search_truncated=truncated, minimum_section_matches=minimum,
        chance_reference_score=chance,
    )


def _required_matches(n: int, m: int) -> int:
    # Chance local matches grow with the logarithm of the search area.
    return max(_MIN_MATCHES, ceil(log2(n * m) * 2 / 3))


def _changes_in(values) -> int:
    count, anchor = 0, None
    for value in values:
        if anchor is not None and abs(value - anchor) >= _CHANGE_CENTS:
            count += 1
        anchor = value
    return count


def _split(steps, table):
    """Cut a path wherever a long unsupported run separates matched material."""
    pieces, current, pending = [], [], []
    for step in steps:
        code, i, j = step
        if code in (DIAGONAL, HOLD_SOURCE, HOLD_CANDIDATE) and table[i][j] == 1:
            if current and len(pending) >= _SPLIT_RUN:
                pieces.append(current)
                current = []
            elif current:
                current.extend(pending)
            current.append(step)
            pending = []
        elif current:
            pending.append(step)
    if current:
        pieces.append(current)
    return pieces


def _summarize(steps, table) -> _Found:
    pairs, source, candidate = [], set(), set()
    score = mismatched = unobserved = skipped_source = skipped_candidate = held = 0
    for code, i, j in steps:
        if code == SKIP_SOURCE:
            skipped_source += 1
            source.add(i)
        elif code == SKIP_CANDIDATE:
            skipped_candidate += 1
            candidate.add(j)
        else:
            consumed = [(i, j)]
            if code == HOLD_SOURCE:
                consumed.insert(0, (i - 1, j))
                held += 1
            elif code == HOLD_CANDIDATE:
                consumed.insert(0, (i, j - 1))
                held += 1
            for a, b in consumed:
                source.add(a)
                candidate.add(b)
                if table[a][b] == 1:
                    pairs.append((a, b))
                elif table[a][b] == 2:
                    unobserved += 1
                else:
                    mismatched += 1
    # Same weights as best_path: a hold's second pair earns HOLD, not MATCH.
    # Both held pairs are matches by construction.
    score = (
        len(pairs) * MATCH - held * (MATCH - HOLD) + mismatched * MISMATCH
        + unobserved * UNOBSERVED + (skipped_source + skipped_candidate) * GAP
    )
    return _Found(
        score, range(min(source), max(source) + 1), range(min(candidate), max(candidate) + 1),
        tuple(pairs), mismatched, unobserved, skipped_source, skipped_candidate, held,
    )


def _trim_edges(piece, table, accepted):
    """Give short edge overlaps to the earlier, stronger section.

    The remainder is split and gated again, so it stands on its own evidence.
    Repeats and longer partial overlaps are left as found.
    """
    for other in accepted:
        for axis, taken in ((1, other.source), (2, other.candidate)):
            if not piece:
                return []
            found = _summarize(piece, table)
            own = found.source if axis == 1 else found.candidate
            shared = min(own.stop, taken.stop) - max(own.start, taken.start)
            if not (_partly_overlaps(own, taken) and shared <= _EDGE_OVERLAP):
                continue
            held = HOLD_SOURCE if axis == 1 else HOLD_CANDIDATE
            if own.start >= taken.start:
                piece = [s for s in piece if s[axis] - (s[0] == held) >= taken.stop]
            else:
                piece = [s for s in piece if s[axis] < taken.start]
            parts = _split(piece, table)
            piece = max(parts, key=len) if parts else []
    return piece


def _surrogates(values):
    """Deterministic decoys keeping run lengths, step sizes and value range.

    Reversal and pitch mirroring destroy real correspondence while preserving
    the local statistics that make unrelated stepwise material look similar.
    """
    observed = [v for v in values if v is not None]
    pivot = min(observed) + max(observed)
    mirrored = tuple(None if v is None else pivot - v for v in values)
    return values[::-1], mirrored, mirrored[::-1]


def _chance_score(left, right) -> int:
    """Best score obtainable against decoys of the candidate."""
    best = 0
    for decoy in _surrogates(right):
        table = match_table(left, decoy)
        _, steps = best_path(table, bytearray(len(left)), bytearray(len(decoy)))
        for piece in _split(steps, table):
            best = max(best, _summarize(piece, table).score)
    return best


def _supported(found: _Found, left, right, minimum: int, chance: int) -> bool:
    source_matched = {i for i, _ in found.pairs}
    candidate_matched = {j for _, j in found.pairs}
    # Held pairs must not let a few observations satisfy the evidence floor.
    if min(len(source_matched), len(candidate_matched)) < minimum:
        return False
    observed_pairs = len(found.pairs) + found.mismatched
    agreement = len(found.pairs) / observed_pairs
    if agreement < _MIN_AGREEMENT:
        return False
    if found.score <= chance * _CHANCE_MARGIN:
        # Symmetric material matches its own decoys, so near-complete
        # correspondence is accepted on coverage instead.
        # Both sides must be covered: a short input can be "complete" by chance
        # inside a long low-variety one.
        if (len(source_matched) < _NEAR_COMPLETE * sum(v is not None for v in left)
                or len(candidate_matched) < _NEAR_COMPLETE * sum(v is not None for v in right)
                or agreement < _NEAR_COMPLETE_AGREEMENT):
            return False
    for matched, span, values in (
        (source_matched, found.source, left), (candidate_matched, found.candidate, right),
    ):
        if sum(values[k] is not None for k in span) / len(span) < _MIN_OBSERVED:
            return False
        ordered = [values[k] for k in sorted(matched)]
        if not _diverse(ordered) or _changes_in(ordered) < _MIN_CHANGES:
            return False
    return True


def _mostly_inside(span: range, others) -> bool:
    return sum(any(k in other for other in others) for k in span) * 2 >= len(span)


def _search(table, left, right, minimum, chance):
    """Greedy bounded extraction of non-redundant supported correspondences.

    Each round searches once with used source positions blocked and once with
    used candidate positions blocked, so a passage may recur on one side but
    never be rediscovered on both.
    """
    n, m = len(left), len(right)
    used = (bytearray(n), bytearray(m))
    rejected = (bytearray(n), bytearray(m))
    accepted: list[_Found] = []
    cells, truncated = 3 * n * m, False  # chance-reference passes
    for _ in range(MAX_ROUNDS):
        best = None
        for side in (0, 1):
            if side == 1 and not accepted:
                continue
            blocked = [bytearray(rejected[0]), bytearray(rejected[1])]
            blocked[side] = bytearray(a | b for a, b in zip(used[side], rejected[side]))
            cost = (n - sum(blocked[0])) * (m - sum(blocked[1]))
            if cost == 0:
                continue
            if cells + cost > MAX_CELLS:
                truncated = True
                continue
            cells += cost
            score, steps = best_path(table, *blocked)
            if best is None or score > best[0]:
                best = (score, steps, side)
        if best is None or best[0] < minimum * MATCH:
            return accepted, truncated
        _, steps, side = best
        added = False
        for piece in _split(steps, table):
            piece = _trim_edges(piece, table, accepted)
            if not piece:
                continue
            found = _summarize(piece, table)
            if not _supported(found, left, right, minimum, chance):
                continue
            if len(accepted) >= MAX_SECTIONS:
                return accepted, True
            accepted.append(found)
            added = True
            for k in found.source:
                used[0][k] = 1
            for k in found.candidate:
                used[1][k] = 1
        if not added:
            # Exclude the unsupported path so weaker, supported evidence can
            # still be found. Progress is guaranteed because steps is nonempty.
            for _, i, j in steps:
                rejected[0][i] = 1
                rejected[1][j] = 1
    return accepted, True


def _span(pitch: PitchAnalysis, indices: range) -> TimeSpan:
    return TimeSpan(pitch.frames[indices.start].start_sample / SAMPLE_RATE,
                    pitch.frames[indices.stop - 1].end_sample / SAMPLE_RATE)


def _time_scale(pairs):
    if len({i for i, _ in pairs}) < _MIN_SCALE_MATCHES:
        return None, None
    mean_i = sum(i for i, _ in pairs) / len(pairs)
    mean_j = sum(j for _, j in pairs) / len(pairs)
    variance = sum((i - mean_i) ** 2 for i, _ in pairs)
    slope = sum((i - mean_i) * (j - mean_j) for i, j in pairs) / variance
    # Endpoint sampling can push a boundary tempo slightly past the move limits.
    if not 0.45 <= slope <= 2.1:
        return None, None
    extent = max(i for i, _ in pairs) - min(i for i, _ in pairs)
    return slope, (1 + slope) / extent


def _shares(item: _Found, others) -> tuple[bool, bool]:
    return (_mostly_inside(item.source, [o.source for o in others]),
            _mostly_inside(item.candidate, [o.candidate for o in others]))


def _order_chain(found: list[_Found]) -> set[int]:
    """Heaviest chain whose ranges are ordered and disjoint on both sides."""
    chains = []  # (weight, member indices), in source order
    for index in sorted(range(len(found)),
                        key=lambda k: (found[k].source.start, found[k].candidate.start)):
        item = found[index]
        best = (0, ())
        for weight, members in chains:
            last = found[members[-1]]
            if (weight > best[0]
                    and last.source.stop <= item.source.start
                    and last.candidate.stop <= item.candidate.start):
                best = (weight, members)
        chains.append((best[0] + len(item.pairs), best[1] + (index,)))
    return set(max(chains, key=lambda chain: chain[0])[1]) if chains else set()


def _partly_overlaps(a: range, b: range) -> bool:
    """Some shared positions, but too few to call either range a repeat."""
    shared = min(a.stop, b.stop) - max(a.start, b.start)
    return 0 < shared * 2 < min(len(a), len(b))


def _competing(found: list[_Found]) -> set[int]:
    """Sections whose placement partly collides with another on either side."""
    return {
        index for index, item in enumerate(found)
        if any(
            _partly_overlaps(item.source, other.source)
            or _partly_overlaps(item.candidate, other.candidate)
            for k, other in enumerate(found) if k != index
        )
    }


def _relations(found: list[_Found], chain: set[int]):
    relations = ["matched"] * len(found)
    primary = [found[k] for k in sorted(chain)]
    for index, item in enumerate(found):
        if index in chain:
            continue
        source_used, candidate_used = _shares(item, primary)
        if source_used:
            relations[index] = "repeated_in_candidate"
        elif candidate_used:
            relations[index] = "repeated_in_source"
        else:
            primary.append(item)
    contested = _competing(found)
    moved = {
        k for k, r in enumerate(relations)
        if r == "matched" and k not in chain and k not in contested
    }
    return relations, moved


def _gaps(length: int, spans) -> list[range]:
    covered = bytearray(length)
    for span in spans:
        for k in span:
            covered[k] = 1
    gaps, start = [], None
    for k in range(length + 1):
        if k < length and not covered[k]:
            start = k if start is None else start
        elif start is not None:
            gaps.append(range(start, k))
            start = None
    return gaps


def _unmatched(side, pitch, values, spans, minimum):
    result = []
    for gap in _gaps(len(values), spans):
        observed = sum(values[k] is not None for k in gap)
        reason = ("no_periodic_observations" if not observed
                  else "too_little_evidence" if observed < minimum
                  else "no_supported_correspondence")
        result.append(UnmatchedSpan(side, _span(pitch, gap), reason))
    return result


def _between(values, used, start: int, stop: int) -> range | None:
    """Most observed contiguous unused run between two neighbouring sections."""
    best, best_observed, run_start = None, 1, None
    for k in range(start, stop + 1):
        if k < stop and not used[k]:
            run_start = k if run_start is None else run_start
        elif run_start is not None:
            observed = sum(values[i] is not None for i in range(run_start, k))
            if observed > best_observed:
                best, best_observed = range(run_start, k), observed
            run_start = None
    return best


def _classify_changes(found, members, contested, sources, candidates, left, right):
    chain = sorted(members, key=lambda k: found[k].source.start)
    used_source = bytearray(len(left))
    used_candidate = bytearray(len(right))
    for item in found:
        for k in item.source:
            used_source[k] = 1
        for k in item.candidate:
            used_candidate[k] = 1
    changes = []
    for first, second in zip(chain, chain[1:]):
        # A gap beside an uncertain placement is not a supported change.
        if first in contested or second in contested:
            continue
        before, after = found[first], found[second]
        a = _between(left, used_source, before.source.stop, after.source.start)
        b = _between(right, used_candidate, before.candidate.stop, after.candidate.start)
        if a is None and b is None:
            continue
        kind = ("possible_substitution" if a is not None and b is not None
                else "possible_deletion" if a is not None else "possible_insertion")
        changes.append(Change(
            kind,
            None if a is None else _span(sources, a),
            None if b is None else _span(candidates, b),
        ))
    return tuple(changes)


def compare_pitch_sections(source: PitchAnalysis, candidate: PitchAnalysis) -> SectionComparison:
    """Find supported matching sections or abstain; deterministic and bounded.

    Not symmetric: swapping inputs may resolve equal-score ties differently.
    """
    left, right = _observations(source), _observations(candidate)
    observed_left = sum(v is not None for v in left)
    observed_right = sum(v is not None for v in right)
    if min(observed_left, observed_right) < _MIN_MATCHES:
        return _abstain("insufficient_periodic_observations")
    if not _diverse(left) or not _diverse(right):
        return _abstain("insufficient_pitch_variation")

    minimum = _required_matches(len(left), len(right))
    table = match_table(left, right)
    chance = _chance_score(left, right)
    found, truncated = _search(table, left, right, minimum, chance)
    if not found:
        return _abstain("no_supported_section", truncated=truncated, minimum=minimum,
                        chance=chance)

    ambiguous = [False] * len(found)
    for index, item in enumerate(found):
        for other, prior in enumerate(found[:index]):
            if any(_shares(item, [prior])) and item.score >= prior.score * _COMPARABLE_RATIO:
                ambiguous[index] = ambiguous[other] = True

    contested = _competing(found)
    for index in contested:
        ambiguous[index] = True
    chain = _order_chain(found)
    relations, moved = _relations(found, chain)
    sections = []
    for index, item in enumerate(found):
        errors = [abs(left[i] - right[j]) for i, j in item.pairs]
        agreement = len(item.pairs) / (len(item.pairs) + item.mismatched)
        source_span = _span(source, item.source)
        candidate_span = _span(candidate, item.candidate)
        scale, resolution = _time_scale(item.pairs)
        coverage_source = len({i for i, _ in item.pairs}) / len(item.source)
        coverage_candidate = len({j for _, j in item.pairs}) / len(item.candidate)
        stronger = (
            not ambiguous[index] and not truncated
            and item.score > chance * _CHANCE_MARGIN
            and min(len({i for i, _ in item.pairs}), len({j for _, j in item.pairs})) >= 2 * minimum
            and agreement >= 0.9 and min(coverage_source, coverage_candidate) >= 0.8
        )
        sections.append(Section(
            source_span, candidate_span, relations[index], ambiguous[index], index in moved,
            "stronger" if stronger else "limited", len(item.pairs), item.score,
            coverage_source, coverage_candidate, agreement,
            sum(errors) / len(errors), median(errors), max(errors),
            item.mismatched, item.unobserved, item.skipped_source, item.skipped_candidate,
            item.held, candidate_span.start_seconds - source_span.start_seconds,
            scale, resolution,
        ))
    sections.sort(key=lambda s: (s.source_span.start_seconds, s.candidate_span.start_seconds))

    # Unmatched evidence and changes are only meaningful once something aligned.
    unmatched, changes = [], ()
    if not truncated:
        unmatched = (
            _unmatched("source", source, left, [f.source for f in found], minimum)
            + _unmatched("candidate", candidate, right, [f.candidate for f in found], minimum)
        )
        changes = _classify_changes(found, chain, contested, source, candidate, left, right)
    matched_source = {i for item in found for i, _ in item.pairs}
    matched_candidate = {j for item in found for _, j in item.pairs}
    return SectionComparison(
        COMPARISON_VERSION, "compared", None, tuple(sections), tuple(unmatched), changes,
        len(matched_source) / observed_left, len(matched_candidate) / observed_right,
        minimum, chance, truncated,
    )


def compare_result_sections(source_payload: dict, candidate_payload: dict) -> SectionComparison:
    """Strictly hydrate trusted v1 result payloads, mirroring align_authorized_results.

    Not an HTTP input. The caller owns permission checks before and after.
    """
    source = descriptor_from_result(source_payload)
    candidate = descriptor_from_result(candidate_payload)
    if source.acoustic_vector is None or candidate.acoustic_vector is None:
        return _abstain("insufficient_acoustic_evidence")
    return compare_pitch_sections(
        _pitch(source_payload["pitch"]), _pitch(candidate_payload["pitch"]))
