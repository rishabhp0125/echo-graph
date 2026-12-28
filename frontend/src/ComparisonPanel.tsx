import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { Recording, Session } from './api';
import { parseComparisonResult } from './comparisonContract';
import type { ComparisonReason, ComparisonResult, ComparisonSpan } from './comparisonContract';

type CompareClient = {
  compareRecordings(session: Session, workspaceId: string, sourceId: string, candidateId: string,
                    signal?: AbortSignal): Promise<ComparisonResult>;
};

const reasons: Readonly<Record<ComparisonReason, string>> = {
  insufficient_acoustic_evidence: 'Insufficient acoustic evidence.',
  insufficient_periodic_observations: 'Insufficient periodic pitch observations.',
  insufficient_pitch_variation: 'Insufficient pitch variation.',
  insufficient_correspondence: 'Insufficient numerical correspondence.',
  weak_span_coverage: 'Insufficient observation coverage within the candidate spans.',
  insufficient_matched_pitch_variation: 'Insufficient variation in matched pitch observations.',
  ambiguous_repeated_correspondence: 'Ambiguous repeated correspondence.',
};

function displaySpan(span: ComparisonSpan | null): string {
  return span ? `${span.start_seconds.toFixed(2)}–${span.end_seconds.toFixed(2)} s` : 'None reported';
}
function coverage(value: number | null): string {
  return value === null ? 'Unavailable' : `${(100 * value).toFixed(1)}%`;
}

export default function ComparisonPanel({client, session, workspaceId, records, onExpired}: {
  client: CompareClient; session: Session; workspaceId: string; records: Recording[]; onExpired: () => void;
}) {
  const [sourceId, setSourceId] = useState('');
  const [candidateId, setCandidateId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<{
    session: Session; client: CompareClient; workspaceId: string;
    sourceId: string; candidateId: string; evidence: ComparisonResult;
  } | null>(null);
  const active = useRef<AbortController | null>(null);
  const current = records.filter(recording => recording.workspace_id === workspaceId);
  const source = current.find(recording => recording.id === sourceId);
  const candidate = current.find(recording => recording.id === candidateId && recording.id !== sourceId);
  // No response identities are returned by this endpoint. Tag the accepted
  // response with the *request* scope, and hide it immediately on scope changes.
  const visible = source && candidate && result?.session === session &&
    result.client === client && result.workspaceId === workspaceId &&
    result.sourceId === source.id && result.candidateId === candidate.id ? result.evidence : null;

  useEffect(() => {
    setBusy(false);
    setError('');
    setResult(null);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [client, session, workspaceId, source?.id, candidate?.id]);

  async function compare() {
    if (!source || !candidate || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setResult(null);
    setError('');
    try {
      const response = await client.compareRecordings(session, workspaceId, source.id, candidate.id, controller.signal);
      if (controller.signal.aborted) return;
      // Defensive validation at the display boundary as well as the network client.
      const evidence = parseComparisonResult(response);
      setResult({client, session, workspaceId, sourceId: source.id, candidateId: candidate.id, evidence});
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('Comparison is unavailable for these recordings.');
      } else {
        setError('Comparison is unavailable. Try again later.');
      }
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (!controller.signal.aborted) setBusy(false);
      }
    }
  }

  return <section aria-labelledby="comparison-title">
    <h3 id="comparison-title">Compare two recordings</h3>
    <p>Requires completed analysis in an analysis-enabled environment. This compares already-measured
      sparse absolute-pitch observations, not raw audio or a complete musical diff.</p>
    <label>Comparison source<select value={source?.id ?? ''} disabled={busy} onChange={event => {
      const id = event.target.value;
      setSourceId(id);
      if (id === candidateId) setCandidateId('');
      setResult(null); setError('');
    }}>
      <option value="">Choose source recording</option>
      {current.map(item => <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
    </select></label>
    <label>Comparison candidate<select value={candidate?.id ?? ''} disabled={busy} onChange={event => {
      setCandidateId(event.target.value); setResult(null); setError('');
    }}>
      <option value="">Choose candidate recording</option>
      {current.filter(item => item.id !== sourceId).map(item =>
        <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
    </select></label>
    <button type="button" disabled={busy || !source || !candidate} onClick={compare}>Compare selected recordings</button>
    {busy && <p role="status">Comparison request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {visible?.status === 'abstained' && <div role="status">
      <p>No supported alignment.</p>
      <p>{visible.reason && reasons[visible.reason]}</p>
      <p>This does not establish that the recordings are unrelated.</p>
    </div>}
    {visible?.status === 'aligned' && <div role="status">
      <p>Supported numerical correspondence found.</p>
      <p>Matched observations: {visible.matched_observations}</p>
      <p>Mean absolute pitch error: {visible.pitch_error_cents?.toFixed(2)} cents</p>
      <dl>
        <dt>Source: {source?.title}</dt>
        <dd>Aligned span: {displaySpan(visible.source_span)}</dd>
        <dd>Observation coverage within span: {coverage(visible.source_coverage)}</dd>
        <dd>Outside span before: {displaySpan(visible.unmatched_source_before)}</dd>
        <dd>Outside span after: {displaySpan(visible.unmatched_source_after)}</dd>
        <dt>Candidate: {candidate?.title}</dt>
        <dd>Aligned span: {displaySpan(visible.candidate_span)}</dd>
        <dd>Observation coverage within span: {coverage(visible.candidate_coverage)}</dd>
        <dd>Outside span before: {displaySpan(visible.unmatched_candidate_before)}</dd>
        <dd>Outside span after: {displaySpan(visible.unmatched_candidate_after)}</dd>
      </dl>
    </div>}
    {visible && <p>Only sparse monophonic absolute-pitch observations are compared.
      Unobserved audio is not compared; outside spans are not proven structural changes.
      These measurements are heuristic evidence, not calibrated match confidence.
      Tempo, transposition, expressive phrasing and full musical differences are not established.</p>}
  </section>;
}
