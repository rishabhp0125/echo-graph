import {useEffect, useRef, useState} from 'react';
import {MAX_VERSION_ANNOTATIONS, RequestError, validAnnotationText} from './api';
import type {AnnotationDraft, Client, Session, VersionAnnotation} from './api';

export type AnnotationClient = Pick<Client, 'listAnnotations' | 'appendAnnotation'>;

type Props = {
  client: AnnotationClient; session: Session; workspaceId: string; projectId: string;
  ideaId: string; versionId: string; maxMs: number; onExpired: () => void;
};

const seconds = (ms: number) => (ms / 1000).toFixed(3);

export default function AnnotationPanel({client, session, workspaceId, projectId, ideaId, versionId, maxMs, onExpired}: Props) {
  const [history, setHistory] = useState<VersionAnnotation[] | null>(null);
  const [revision, setRevision] = useState<VersionAnnotation | null>(null);
  const [timestamp, setTimestamp] = useState('0');
  const [kind, setKind] = useState<AnnotationDraft['kind']>('note');
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = useRef<AbortController | null>(null);

  useEffect(() => () => active.current?.abort(), []);

  function edit(entry: VersionAnnotation | null) {
    setRevision(entry);
    setTimestamp(entry ? seconds(entry.at_ms) : '0');
    setKind(entry?.kind ?? 'note');
    setText(entry?.text ?? '');
  }

  async function run(operation: (signal: AbortSignal) => Promise<VersionAnnotation[]>, mutation = false) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError('');
    try {
      const rows = await operation(controller.signal);
      if (controller.signal.aborted) return;
      if (rows.some(row => row.at_ms > maxMs)) throw new RequestError('unavailable');
      setHistory(rows);
      edit(null);
    } catch (err) {
      if (controller.signal.aborted) return;
      setHistory(null);
      edit(null);
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('This annotation history or action is unavailable for the selected version.');
      } else {
        setError(mutation
          ? 'The change could not be confirmed. Load annotations before trying again.'
          : 'Annotation history is unavailable. Try loading it again.');
      }
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function load() {
    if (active.current) return;
    setHistory(null);
    edit(null);
    void run(signal => client.listAnnotations(session, workspaceId, projectId, ideaId, versionId, signal));
  }

  const superseded = new Set(history?.map(row => row.previous_id));
  const entryNumbers = new Map(history?.map((row, index) => [row.id, index + 1]));
  const atMs = /^(?:\d+|\d*\.\d{1,3})$/.test(timestamp) ? Math.round(Number(timestamp) * 1000) : NaN;
  const full = history?.length === MAX_VERSION_ANNOTATIONS;
  const canSave = !!history && !busy && !full && !superseded.has(revision?.id ?? '') &&
    Number.isSafeInteger(atMs) && atMs >= 0 && atMs <= maxMs && validAnnotationText(text);

  function save() {
    if (!canSave || !history || active.current) return;
    const draft = {previous_id: revision?.id ?? null, at_ms: atMs, kind, text: text.trim()};
    void run(async signal => {
      const row = await client.appendAnnotation(session, workspaceId, projectId, ideaId, versionId, draft, signal);
      if (entryNumbers.has(row.id)) throw new RequestError('unavailable');
      return [...history, row];
    }, true);
  }

  return <>
    <button type="button" className="secondary" disabled={busy} onClick={load}>Load annotations</button>
    {busy && <p role="status">Annotation request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {history && <>
      {history.length ? <ol aria-label="Annotation history">{history.map((row, index) =>
        <li key={row.id}>
          <strong>{row.kind === 'note' ? 'Note' : 'Milestone'} at {seconds(row.at_ms)} s</strong>
          {row.previous_id !== null && <p>Revision of entry {entryNumbers.get(row.previous_id)}</p>}
          <p>{row.text}</p>
          {superseded.has(row.id) ? <p>Superseded</p> : !full &&
            <button type="button" className="secondary" disabled={busy} onClick={() => edit(row)}>
              Revise entry {index + 1}
            </button>}
        </li>)}</ol> : <p>No annotations yet.</p>}
      {full ? <p>This version has reached its limit of {MAX_VERSION_ANNOTATIONS} annotation entries.</p> :
        <form onSubmit={event => {event.preventDefault(); save();}}>
          {revision && <p>Revising entry {entryNumbers.get(revision.id)}. Earlier entries stay in the history.</p>}
          <label>Annotation kind<select value={kind} disabled={busy || !!revision}
            onChange={event => setKind(event.target.value === 'milestone' ? 'milestone' : 'note')}>
            <option value="note">Note</option><option value="milestone">Milestone</option>
          </select></label>
          <label>Time in seconds<input type="number" required min={0} max={seconds(maxMs)} step="0.001"
            value={timestamp} disabled={busy} onChange={event => setTimestamp(event.target.value)} /></label>
          <p>Choose a time from 0 to {seconds(maxMs)} seconds.</p>
          <label>Annotation text<input required maxLength={1000} value={text} disabled={busy}
            onChange={event => setText(event.target.value)} /></label>
          <button type="submit" disabled={!canSave}>{revision ? 'Save revision' : 'Add annotation'}</button>
          {revision && <button type="button" className="secondary" disabled={busy} onClick={() => edit(null)}>Cancel revision</button>}
        </form>}
    </>}
  </>;
}
