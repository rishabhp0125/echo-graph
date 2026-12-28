import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { Client, Recording, SearchComponent, SearchResult, Session } from './api';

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
  const active = useRef<AbortController | null>(null);
  const current = records.filter(item => item.workspace_id === workspaceId);
  const source = current.find(item => item.id === sourceId);
  useEffect(() => () => active.current?.abort(), []);
  // The parent remounts this panel during library refresh or scope change.
  // Only references in the currently authorized library may be presented.
  const visible = result && source ? result.matches.flatMap(match => {
    const recording = current.find(item => item.id === match.recording_id);
    return recording && recording.id !== source.id ? [{match, recording}] : [];
  }) : [];

  function reset() { setResult(null); setNotice(''); setError(''); }

  async function run(action: 'index' | 'search') {
    if (!source || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    reset();
    try {
      if (action === 'index') {
        await client.indexRecording(session, workspaceId, source.id, controller.signal);
        if (!controller.signal.aborted) setNotice('Index updated for selected recording.');
      } else {
        const matches = await client.searchRecording(session, workspaceId, source.id, {
          component, limit: 5, transposition_invariant: component === 'pitch_class' && rotation,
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
    <p>Requires an analysis-enabled environment and completed analysis. Only indexed
      recordings are compared; this whole-recording baseline does not identify matched passages.</p>
    <label>Source recording<select value={sourceId} disabled={busy}
      onChange={event => { setSourceId(event.target.value); reset(); }}>
      <option value="">Choose a recording</option>
      {current.map(item => <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
    </select></label>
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
  </section>;
}
