import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { Client, PassageResult, Recording, SearchComponent, SearchResult, Session } from './api';
import type { ComparisonSpan } from './comparisonContract';

const DISPLAY_LIMIT = 5;

function timeRange(span: ComparisonSpan): string {
  return span.start_seconds.toFixed(2) + '–' + span.end_seconds.toFixed(2) + ' s';
}

export default function SearchPanel({ client, session, workspaceId, records, onExpired }: {
  client: Client; session: Session; workspaceId: string; records: Recording[]; onExpired: () => void;
}) {
  const [sourceId, setSourceId] = useState('');
  const [component, setComponent] = useState<SearchComponent>('acoustic');
  const [rotation, setRotation] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [result, setResult] = useState<SearchResult | null>(null);
  const [passages, setPassages] = useState<PassageResult | null>(null);
  const active = useRef<AbortController | null>(null);
  const current = records.filter(item => item.workspace_id === workspaceId);
  const source = current.find(item => item.id === sourceId);
  useEffect(() => () => active.current?.abort(), []);
  // The parent remounts this panel during library refresh or scope change.
  // Only references in the currently authorized library may be presented.
  function libraryMatches<Match extends {recording_id: string}>(matches: readonly Match[]) {
    return source ? matches.flatMap(match => {
      const recording = current.find(item => item.id === match.recording_id);
      return recording && recording.id !== source.id ? [{match, recording}] : [];
    }) : [];
  }
  const visible = libraryMatches(result?.matches ?? []);
  const visiblePassages = libraryMatches(passages?.matches ?? []);

  function reset() { setResult(null); setPassages(null); setNotice(''); setError(''); }

  async function run(action: 'index' | 'search' | 'passages') {
    if (!source || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    reset();
    try {
      if (action === 'index') {
        await client.indexRecording(session, workspaceId, source.id, controller.signal);
        if (!controller.signal.aborted) setNotice('Index updated for selected recording.');
      } else if (action === 'passages') {
        const found = await client.searchPassages(session, workspaceId, source.id, DISPLAY_LIMIT, controller.signal);
        if (!controller.signal.aborted) {
          if (libraryMatches(found.matches).length !== found.matches.length) {
            setError('Search results do not match the current library. Refresh recordings and try again.');
          } else setPassages(found);
        }
      } else {
        const matches = await client.searchRecording(session, workspaceId, source.id, {
          component, limit: DISPLAY_LIMIT, transposition_invariant: component === 'pitch_class' && rotation,
        }, controller.signal);
        if (!controller.signal.aborted) {
          if (matches.matches.some(match => !current.some(item => item.id === match.recording_id))) {
            setError('Search results do not match the current library. Refresh recordings and try again.');
          } else setResult(matches);
        }
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('Analysis or retrieval is unavailable for this recording.');
      } else {
        setError(err instanceof RequestError ? err.message : 'Search is unavailable. Try again later.');
      }
    } finally {
      if (active.current === controller) active.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section aria-labelledby="similar-title">
    <h3 id="similar-title">Find similar recordings</h3>
    <p>Search requires an analysis-enabled environment and completed analysis for the source.
      Index recordings before searching for them as candidates.</p>
    <label>Source recording<select value={sourceId} disabled={busy}
      onChange={event => { setSourceId(event.target.value); reset(); }}>
      <option value="">Choose a recording</option>
      {current.map(item => <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
    </select></label>
    <p>Whole-recording search ranks candidates by the selected numeric component.</p>
    <label>Compare by<select value={component} disabled={busy} onChange={event => {
      setComponent(event.target.value as SearchComponent); setRotation(false); reset();
    }}>
      <option value="acoustic">Acoustic statistics</option>
      <option value="pitch_class">Unordered pitch classes</option>
    </select></label>
    {component === 'pitch_class' && <label>Pitch-class comparison<select value={rotation ? 'rotate' : 'fixed'}
      disabled={busy} onChange={event => { setRotation(event.target.value === 'rotate'); reset(); }}>
      <option value="fixed">Fixed pitch classes</option>
      <option value="rotate">Allow histogram rotation</option>
    </select></label>}
    <div className="section-heading">
      <button type="button" className="secondary" disabled={busy || !source} onClick={() => run('index')}>Index selected recording</button>
      <button type="button" disabled={busy || !source} onClick={() => run('search')}>Search similar recordings</button>
    </div>
    <p>Passage search checks up to 10 indexed acoustic candidates for sparse absolute-pitch
      alignment and returns up to {DISPLAY_LIMIT} ranked passages. It omits candidates with
      insufficient or ambiguous alignment evidence. The ranking uses a heuristic and gives
      no calibrated confidence.</p>
    <button type="button" disabled={busy || !source} onClick={() => run('passages')}>Search for passages</button>
    {busy && <p role="status">Retrieval request in progress…</p>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {result?.status === 'insufficient_query_evidence' && <p role="status">Not enough supported evidence in the source recording.</p>}
    {result && result.status !== 'insufficient_query_evidence' && !visible.length &&
      <p role="status">No comparable indexed recordings in the current library.</p>}
    {result?.source_span_seconds && <p>Source analysis span: {result.source_span_seconds[0].toFixed(2)}–{result.source_span_seconds[1].toFixed(2)} s</p>}
    {visible.length > 0 && <div>
      <p>Measured distance: lower means closer on the selected numerical component; it is not match confidence.</p>
      <ul className="recording-list">{visible.map(({recording, match}) => <li key={recording.id}>
        <strong>{recording.title}</strong>
        <span>Selected distance: {match.selected_distance.toFixed(3)}</span>
        <span>Analysis span: {match.analysis_span_seconds[0].toFixed(2)}–{match.analysis_span_seconds[1].toFixed(2)} s</span>
        <span>Acoustic distance: {match.evidence.acoustic_distance?.toFixed(3) ?? 'Unavailable'}</span>
        <span>Pitch-class distance: {match.evidence.pitch_class_distance?.toFixed(3) ?? 'Unavailable'}</span>
        {result?.transposition_invariant && match.evidence.candidate_rotation !== null &&
          <span>Histogram rotation: {match.evidence.candidate_rotation} bins (not inferred transposition)</span>}
      </li>)}</ul>
    </div>}
    {passages?.status === 'insufficient_query_evidence' &&
      <p role="status">The source has too little supported evidence for passage search.</p>}
    {passages?.status === 'no_comparable_passages' &&
      <p role="status">No comparable passages were found among the indexed candidates checked.</p>}
    {passages?.status === 'ranked' && source && visiblePassages.length === passages.matches.length &&
      <section aria-labelledby="passage-results-title">
        <h4 id="passage-results-title">Ranked passages</h4>
        <p>Source recording: {source.title} — {source.filename}. Times are measured from the
          start of each recording.</p>
        <ol className="recording-list">{visiblePassages.map(({recording, match}) => <li key={recording.id}>
          <strong>{recording.title} — {recording.filename}</strong>
          <span>Source time range: {timeRange(match.alignment.source_span)}</span>
          <span>Candidate time range: {timeRange(match.alignment.candidate_span)}</span>
          <span>Matched pitch observations: {match.alignment.matched_observations}</span>
        </li>)}</ol>
      </section>}
  </section>;
}
