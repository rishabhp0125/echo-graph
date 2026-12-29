import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { Client, PassageResult, Recording, SearchComponent, SearchMatch, SearchResult, Session } from './api';
import type { ComparisonSpan } from './comparisonContract';

const DISPLAY_LIMIT = 5;
const WEIGHTED_CANDIDATE_LIMIT = 10;
const WEIGHT_OPTIONS = [10, 20, 30, 40, 50, 60, 70, 80, 90];
const MAX_FILTER_LENGTH = 160;
type SearchMode = SearchComponent | 'weighted';
type LibrarySearchMatch = { recording: Recording; match: SearchMatch };

function normalizedText(value: string): string {
  return value.normalize('NFC').toLowerCase();
}

function WeightedResults({ candidates, acousticWeight, query }: {
  candidates: LibrarySearchMatch[]; acousticWeight: number; query: string;
}) {
  const terms = normalizedText(query).trim().split(/\s+/u).filter(Boolean);
  const visible = candidates.filter(({recording}) => {
    const title = normalizedText(recording.title);
    const filename = normalizedText(recording.filename);
    return terms.every(term => title.includes(term) || filename.includes(term));
  });
  const weighted: (LibrarySearchMatch & { distance: number; pitchDistance: number })[] = [];
  const fallback: LibrarySearchMatch[] = [];
  for (const entry of visible) {
    const pitchDistance = entry.match.evidence.pitch_class_distance;
    if (pitchDistance === null) {
      fallback.push(entry);
    } else {
      // The validated acoustic response guarantees that selected_distance is acoustic.
      const distance = (acousticWeight * entry.match.selected_distance + (100 - acousticWeight) * pitchDistance) / 100;
      weighted.push({...entry, distance, pitchDistance});
    }
  }
  weighted.sort((left, right) => left.distance - right.distance);

  return <>
    <p role="status">Showing {visible.length} of {candidates.length} returned acoustic candidates.</p>
    {!visible.length && <p>No returned candidates match the title or filename filter.</p>}
    {weighted.length > 0 && <section aria-labelledby="weighted-results-title">
      <h4 id="weighted-results-title">Weighted results</h4>
      <ol className="recording-list">{weighted.map(({recording, match, distance, pitchDistance}) => <li key={recording.id}>
        <strong>{recording.title} — {recording.filename}</strong>
        <span>Weighted distance: {distance.toFixed(3)}</span>
        <span>Acoustic distance: {match.selected_distance.toFixed(3)}</span>
        <span>Pitch-class distance: {pitchDistance.toFixed(3)}</span>
        <span>Analysis span: {match.analysis_span_seconds[0].toFixed(2)}–{match.analysis_span_seconds[1].toFixed(2)} s</span>
      </li>)}</ol>
    </section>}
    {fallback.length > 0 && <section aria-labelledby="acoustic-fallback-title">
      <h4 id="acoustic-fallback-title">Acoustic-only fallback</h4>
      <p>Pitch-class distance is unavailable for these recording pairs. They are ranked separately by acoustic distance.</p>
      <ol className="recording-list">{fallback.map(({recording, match}) => <li key={recording.id}>
        <strong>{recording.title} — {recording.filename}</strong>
        <span>Acoustic distance: {match.selected_distance.toFixed(3)}</span>
        <span>Analysis span: {match.analysis_span_seconds[0].toFixed(2)}–{match.analysis_span_seconds[1].toFixed(2)} s</span>
      </li>)}</ol>
    </section>}
  </>;
}

function timeRange(span: ComparisonSpan): string {
  return span.start_seconds.toFixed(2) + '–' + span.end_seconds.toFixed(2) + ' s';
}

type SearchPanelProps = {
  client: Pick<Client, 'indexRecording' | 'searchRecording' | 'searchPassages'>;
  session: Session; workspaceId: string; records: Recording[]; onExpired: () => void;
};

function CurrentSearch({ client, session, workspaceId, records, onExpired }: SearchPanelProps) {
  const [sourceId, setSourceId] = useState('');
  const [mode, setMode] = useState<SearchMode>('acoustic');
  const [acousticWeight, setAcousticWeight] = useState(50);
  const [query, setQuery] = useState('');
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
  const weighted = mode === 'weighted';
  const scopeChanged = result && visible.length !== result.matches.length;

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
        const component = weighted ? 'acoustic' : mode;
        const matches = await client.searchRecording(session, workspaceId, source.id, {
          component, limit: weighted ? WEIGHTED_CANDIDATE_LIMIT : DISPLAY_LIMIT,
          transposition_invariant: component === 'pitch_class' && rotation,
        }, controller.signal);
        if (!controller.signal.aborted) {
          if (libraryMatches(matches.matches).length !== matches.matches.length) {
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
    <p>Whole-recording search ranks candidates by the selected distance or weighted combination.</p>
    <label>Compare by<select value={mode} disabled={busy} onChange={event => {
      setMode(event.target.value as SearchMode); setRotation(false); setQuery(''); reset();
    }}>
      <option value="acoustic">Acoustic statistics</option>
      <option value="pitch_class">Unordered pitch classes</option>
      <option value="weighted">Weighted acoustic and pitch-class distances</option>
    </select></label>
    {mode === 'pitch_class' && <label>Pitch-class comparison<select value={rotation ? 'rotate' : 'fixed'}
      disabled={busy} onChange={event => { setRotation(event.target.value === 'rotate'); reset(); }}>
      <option value="fixed">Fixed pitch classes</option>
      <option value="rotate">Allow histogram rotation</option>
    </select></label>}
    {weighted && <>
      <label>Acoustic weight<select value={acousticWeight}
        onChange={event => setAcousticWeight(Number(event.target.value))}>
        {WEIGHT_OPTIONS.map(weight => <option key={weight} value={weight}>
          {weight}% acoustic / {100 - weight}% pitch class
        </option>)}
      </select></label>
      <label>Filter returned candidates by title or filename
        <input type="search" value={query} maxLength={MAX_FILTER_LENGTH} autoComplete="off"
          onChange={event => setQuery(event.target.value.slice(0, MAX_FILTER_LENGTH))} />
      </label>
      <p>Weighted search uses up to {WEIGHTED_CANDIDATE_LIMIT} indexed candidates returned by acoustic distance.
        It multiplies each distance by its selected weight and adds them, using fixed pitch classes.
        Lower distances rank first and ties keep acoustic order. The title and filename filter only narrows
        the returned candidates. Distances give no calibrated confidence.</p>
    </>}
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
    {scopeChanged && <p role="alert" className="error">Search results do not match the current library. Refresh recordings and try again.</p>}
    {result?.status === 'no_comparable_candidates' &&
      <p role="status">No comparable indexed recordings in the current library.</p>}
    {!scopeChanged && source && result?.source_span_seconds && <p>Source analysis span: {result.source_span_seconds[0].toFixed(2)}–{result.source_span_seconds[1].toFixed(2)} s</p>}
    {!scopeChanged && weighted && visible.length > 0 &&
      <WeightedResults candidates={visible} acousticWeight={acousticWeight} query={query} />}
    {!scopeChanged && !weighted && visible.length > 0 && <div>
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

export default function SearchPanel(props: SearchPanelProps) {
  return <CurrentSearch key={props.workspaceId} {...props} />;
}
