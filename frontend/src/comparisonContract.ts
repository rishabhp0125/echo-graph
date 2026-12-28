// Strict browser allowlist for the opt-in numerical comparison endpoint.
// No raw observations, job IDs or unrecognized response fields cross this boundary.
const LIMITATIONS = [
  'sparse_monophonic_observations',
  'absolute_pitch_only',
  'unobserved_audio_not_compared',
  'heuristic_evidence_not_calibrated_confidence',
  'outside_aligned_span_not_proven_structural_change',
] as const;

const REASONS = [
  'insufficient_acoustic_evidence',
  'insufficient_periodic_observations',
  'insufficient_pitch_variation',
  'insufficient_correspondence',
  'weak_span_coverage',
  'insufficient_matched_pitch_variation',
  'ambiguous_repeated_correspondence',
] as const;
export type ComparisonReason = typeof REASONS[number];
export type ComparisonSpan = Readonly<{start_seconds: number; end_seconds: number}>;
export type ComparisonResult = Readonly<{
  version: 'sparse-pitch-local-v1';
  status: 'aligned' | 'abstained';
  reason: ComparisonReason | null;
  source_span: ComparisonSpan | null;
  candidate_span: ComparisonSpan | null;
  matched_observations: number;
  source_coverage: number | null;
  candidate_coverage: number | null;
  pitch_error_cents: number | null;
  unmatched_source_before: ComparisonSpan | null;
  unmatched_source_after: ComparisonSpan | null;
  unmatched_candidate_before: ComparisonSpan | null;
  unmatched_candidate_after: ComparisonSpan | null;
  limitations: readonly typeof LIMITATIONS[number][];
}>;

function invalid(): never { throw new Error('Comparison response unavailable.'); }
function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function exact(value: Record<string, unknown>, keys: readonly string[]) {
  return Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
}
function numberIn(value: unknown, low: number, high: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < low || value > high) invalid();
  return value;
}
function span(value: unknown): ComparisonSpan | null {
  if (value === null) return null;
  if (!isObject(value) || !exact(value, ['start_seconds', 'end_seconds'])) invalid();
  const start = numberIn(value.start_seconds, 0, 300);
  const end = numberIn(value.end_seconds, 0, 300);
  if (end <= start) invalid();
  return {start_seconds: start, end_seconds: end};
}
function outside(aligned: ComparisonSpan, before: ComparisonSpan | null, after: ComparisonSpan | null) {
  if (before ? before.start_seconds !== 0 || before.end_seconds !== aligned.start_seconds : aligned.start_seconds !== 0) invalid();
  if (after && after.start_seconds !== aligned.end_seconds) invalid();
}
function nullable(value: unknown, low: number, high: number) {
  return value === null ? null : numberIn(value, low, high);
}

export function parseComparisonResult(value: unknown): ComparisonResult {
  if (!isObject(value) || !exact(value, [
    'version','status','reason','source_span','candidate_span','matched_observations',
    'source_coverage','candidate_coverage','pitch_error_cents','unmatched_source_before',
    'unmatched_source_after','unmatched_candidate_before','unmatched_candidate_after','limitations',
  ])) invalid();
  if (value.version !== 'sparse-pitch-local-v1' ||
      (value.status !== 'aligned' && value.status !== 'abstained')) invalid();
  const reason = value.reason === null ? null : REASONS.find(item => item === value.reason);
  if (reason === undefined) invalid();
  if (!Array.isArray(value.limitations) || value.limitations.length !== LIMITATIONS.length ||
      !LIMITATIONS.every((item, i) => (value.limitations as unknown[])[i] === item)) invalid();
  const matched = numberIn(value.matched_observations, 0, 600); // 300 seconds at 2 observations/sec
  if (!Number.isInteger(matched)) invalid();
  const source = span(value.source_span), candidate = span(value.candidate_span);
  const sourceCoverage = nullable(value.source_coverage, 0.8, 1);
  const candidateCoverage = nullable(value.candidate_coverage, 0.8, 1);
  const pitchError = nullable(value.pitch_error_cents, 0, 50);
  const sourceBefore = span(value.unmatched_source_before), sourceAfter = span(value.unmatched_source_after);
  const candidateBefore = span(value.unmatched_candidate_before), candidateAfter = span(value.unmatched_candidate_after);
  if (value.status === 'abstained') {
    if (reason === null || matched !== 0 || [source, candidate, sourceCoverage, candidateCoverage,
      pitchError, sourceBefore, sourceAfter, candidateBefore, candidateAfter].some(item => item !== null)) invalid();
  } else {
    if (reason !== null || matched < 8 || source === null || candidate === null ||
        sourceCoverage === null || candidateCoverage === null || pitchError === null) invalid();
    outside(source, sourceBefore, sourceAfter);
    outside(candidate, candidateBefore, candidateAfter);
  }
  return {version: value.version, status: value.status, reason,
    source_span: source, candidate_span: candidate, matched_observations: matched,
    source_coverage: sourceCoverage, candidate_coverage: candidateCoverage, pitch_error_cents: pitchError,
    unmatched_source_before: sourceBefore, unmatched_source_after: sourceAfter,
    unmatched_candidate_before: candidateBefore, unmatched_candidate_after: candidateAfter,
    limitations: [...LIMITATIONS]};
}
