import type { PassageResult } from '../src/api';

// Matches the backend's allowlisted response for an authorized alignment.
export function rankedPassage(recordingId: string): PassageResult {
  return {
    status: 'ranked',
    matches: [{
      recording_id: recordingId,
      alignment: {
        version: 'sparse-pitch-local-v1', status: 'aligned', reason: null,
        source_span: {start_seconds: 1, end_seconds: 6},
        candidate_span: {start_seconds: 0.5, end_seconds: 5.5},
        matched_observations: 10, source_coverage: 1, candidate_coverage: 1, pitch_error_cents: 20,
        unmatched_source_before: {start_seconds: 0, end_seconds: 1},
        unmatched_source_after: {start_seconds: 6, end_seconds: 10},
        unmatched_candidate_before: {start_seconds: 0, end_seconds: 0.5},
        unmatched_candidate_after: {start_seconds: 5.5, end_seconds: 10},
        limitations: [
          'sparse_monophonic_observations', 'absolute_pitch_only', 'unobserved_audio_not_compared',
          'heuristic_evidence_not_calibrated_confidence', 'outside_aligned_span_not_proven_structural_change',
        ],
      },
    }],
    limitations: [
      'indexed_candidates_only', 'bounded_sparse_absolute_pitch_alignment', 'abstentions_excluded',
      'ranking_not_calibrated_match_confidence',
    ],
  };
}
