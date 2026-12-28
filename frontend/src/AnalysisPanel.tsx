import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { AnalysisJob, Client, Recording, Session } from './api';

const statusLabel: Record<AnalysisJob['status'], string> = {
  queued: 'Queued',
  running: 'Running',
  succeeded: 'Succeeded',
  failed: 'Failed',
};
const failureLabel: Record<NonNullable<AnalysisJob['failure_code']>, string> = {
  decode_failed: 'The recording could not be decoded.',
  processing_failed: 'The analysis could not be completed.',
  lease_expired: 'The worker did not finish within its permitted lease.',
};

export default function AnalysisPanel({ client, session, workspaceId, records, onExpired }: {
  client: Pick<Client, 'enqueueAnalysis' | 'getAnalysisStatus'>;
  session: Session; workspaceId: string; records: Recording[]; onExpired: () => void;
}) {
  const [sourceId, setSourceId] = useState('');
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState<AnalysisJob | null>(null);
  const [error, setError] = useState('');
  const active = useRef<AbortController | null>(null);
  const current = records.filter(item => item.workspace_id === workspaceId);
  const source = current.find(item => item.id === sourceId);
  const visible = source && job?.workspace_id === workspaceId && job.recording_id === source.id ? job : null;

  // Workspaces remount the panel on library refresh. Also cancel an in-flight
  // request when the caller changes scope or its selected recording disappears.
  useEffect(() => {
    setBusy(false);
    setJob(null);
    setError('');
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [client, session, workspaceId, source?.id]);

  async function run(action: 'enqueue' | 'status') {
    if (!source || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setJob(null);
    setError('');
    try {
      const result = await (action === 'enqueue'
        ? client.enqueueAnalysis(session, workspaceId, source.id, controller.signal)
        : client.getAnalysisStatus(session, workspaceId, source.id, controller.signal));
      if (controller.signal.aborted) return;
      if (result.workspace_id !== workspaceId || result.recording_id !== source.id) {
        setError('Analysis status does not match the selected recording.');
      } else {
        setJob(result);
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('Analysis or its status is unavailable for this recording.');
      } else {
        setError(err instanceof RequestError ? new RequestError(err.code).message
          : 'Analysis is unavailable. Try again later.');
      }
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (!controller.signal.aborted) setBusy(false);
      }
    }
  }

  return <section aria-labelledby="analysis-title">
    <h3 id="analysis-title">Recording analysis</h3>
    <p>Requires an analysis-enabled environment. Requesting analysis queues a job or
      returns the existing job; it does not run a worker or restart a failed job.
      Check status manually.</p>
    <label>Recording to analyze<select value={source?.id ?? ''} disabled={busy}
      onChange={event => { setSourceId(event.target.value); setJob(null); setError(''); }}>
      <option value="">Choose a recording</option>
      {current.map(item => <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
    </select></label>
    <div className="section-heading">
      <button type="button" disabled={busy || !source} onClick={() => run('enqueue')}>Request analysis</button>
      <button type="button" className="secondary" disabled={busy || !source}
        onClick={() => run('status')}>Check analysis status</button>
    </div>
    {busy && <p role="status">Analysis request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {visible && <div role="status">
      <p>Analysis status: {statusLabel[visible.status]}</p>
      <p>Worker attempts: {visible.attempts} of 3</p>
      {visible.failure_code && <p>{failureLabel[visible.failure_code]}</p>}
      {visible.status === 'queued' && <p>Waiting for an available worker.</p>}
      {visible.status === 'succeeded' && <p>Analysis completed. Index the recording before searching it.</p>}
      {visible.status === 'failed' && <p>No additional attempt is requested by this panel.</p>}
    </div>}
  </section>;
}
