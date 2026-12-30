import {useLayoutEffect, useRef, useState} from 'react';
import {RequestError} from './api';
import type {Client, Session} from './api';

export type PreferredTakeClient = Pick<Client, 'getPreferredTake' | 'setPreferredTake'>;

type Props = {
  client: PreferredTakeClient; session: Session; workspaceId: string; projectId: string; ideaId: string;
  versionIds: readonly string[]; labelFor: (id: string) => string; canEdit: boolean; onExpired: () => void;
};

export default function PreferredTakePanel({client, session, workspaceId, projectId, ideaId, versionIds,
  labelFor, canEdit, onExpired}: Props) {
  const [preferred, setPreferred] = useState<string | null>();
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const active = useRef<AbortController | null>(null);

  useLayoutEffect(() => () => active.current?.abort(), []);

  async function request(change?: {versionId: string | null}) {
    if (active.current) return;
    const controller = new AbortController();
    const {signal} = controller;
    active.current = controller;
    setBusy(true);
    setError('');
    if (!change) {
      setPreferred(undefined);
      setDraft('');
    }
    try {
      const {version_id: id} = change
        ? await client.setPreferredTake(session, workspaceId, projectId, ideaId, change.versionId, signal)
        : await client.getPreferredTake(session, workspaceId, projectId, ideaId, signal);
      if (signal.aborted) return;
      if (change && (id?.toLowerCase() ?? null) !== (change.versionId?.toLowerCase() ?? null)) {
        throw new RequestError('unavailable');
      }
      const matches = id === null ? [] : versionIds.filter(version => version.toLowerCase() === id.toLowerCase());
      if (id !== null && matches.length !== 1) {
        setPreferred(undefined);
        setDraft('');
        setError('The preferred take is unavailable in this graph. Refresh the version graph before loading it again.');
        return;
      }
      setPreferred(matches[0] ?? null);
      setDraft('');
    } catch (err) {
      if (signal.aborted) return;
      setPreferred(undefined);
      setDraft('');
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('The preferred take or requested action is unavailable for this idea. Reload the preferred take to continue.');
      } else {
        setError(change ? 'The change could not be confirmed. Reload the preferred take before trying again.'
          : 'The preferred take is unavailable. Reload it to try again.');
      }
    } finally {
      active.current = null;
      if (!signal.aborted) setBusy(false);
    }
  }

  const canSelect = canEdit && !busy && preferred !== undefined && draft !== preferred && versionIds.includes(draft);
  const canClear = canEdit && !busy && typeof preferred === 'string';

  return <section aria-labelledby="preferred-take-heading">
    <h4 id="preferred-take-heading">Preferred take</h4>
    <button type="button" className="secondary" disabled={busy} onClick={() => void request()}>
      {preferred === undefined && !error ? 'Load preferred take' : 'Reload preferred take'}
    </button>
    {busy && <p role="status">Preferred take request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {preferred !== undefined && <>
      <p role="status">{preferred === null ? 'No preferred take selected.' : `Current preferred take: ${labelFor(preferred)}`}</p>
      {canEdit && versionIds.length > 0 && <>
        <label>Version for preferred take<select disabled={busy} value={draft} onChange={event => setDraft(event.target.value)}>
          <option value="">Choose a version</option>
          {versionIds.map(id => <option key={id} value={id}>{labelFor(id)}</option>)}
        </select></label>
        <button type="button" disabled={!canSelect} onClick={() => {if (canSelect) void request({versionId: draft});}}>
          Set preferred take
        </button>
        <button type="button" className="secondary" disabled={!canClear}
          onClick={() => {if (canClear) void request({versionId: null});}}>Clear preferred take</button>
      </>}
    </>}
  </section>;
}
