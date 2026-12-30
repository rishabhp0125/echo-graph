import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { isLoopbackHost, RequestError } from './api';
import SearchPanel from './SearchPanel';
import GraphPanel from './GraphPanel';
import ComparisonPanel from './ComparisonPanel';
import AnalysisPanel from './AnalysisPanel';
import LibraryFilter from './LibraryFilter';
import MemberPanel from './MemberPanel';
import type { Client, Session, Workspace, Recording } from './api';

function message(error: unknown): string {
  return error instanceof RequestError ? error.message : 'Something went wrong. Try again.';
}

function SignIn({ client, signedIn }: { client: Client; signedIn: (session: Session) => void }) {
  const active = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => () => active.current?.abort(), []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (active.current) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const controller = new AbortController();
    active.current = controller;
    setBusy(true);
    setError('');
    // Clear the password control immediately, including on unsuccessful login.
    const email = String(data.get('email') ?? '');
    const password = String(data.get('password') ?? '');
    form.reset();
    try {
      const session = await client.signIn(email, password, controller.signal);
      if (!controller.signal.aborted) signedIn(session);
    } catch (err) {
      if (!controller.signal.aborted) setError(message(err));
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <section className="panel auth" aria-labelledby="sign-in-title">
    <h1 id="sign-in-title">Sign in</h1>
    <p>Access your private EchoGraph workspaces with an existing verified account.</p>
    <form onSubmit={submit}>
      <label>Email<input name="email" type="email" autoComplete="username" maxLength={254} required disabled={busy} /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" maxLength={4096} required disabled={busy} /></label>
      <button type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
    {error && <p role="alert" className="error">{error}</p>}
  </section>;
}

function Recordings({ client, session, workspace, onExpired }: {
  client: Client; session: Session; workspace: Workspace; onExpired: () => void;
}) {
  const [records, setRecords] = useState<Recording[]>([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [requestingErasure, setRequestingErasure] = useState(false);
  const [erasureError, setErasureError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [attested, setAttested] = useState(false);
  const fileInput = useRef<HTMLInputElement | null>(null);
  const uploadRequest = useRef<AbortController | null>(null);
  const erasureRequest = useRef<AbortController | null>(null);
  // The current workspace response may omit the role. Only the server can
  // authorize the request, even when the last known role was owner.
  const canRequestErasure = client.recordingErasureEnabled && isLoopbackHost(window.location.hostname) &&
    (workspace.role === undefined || workspace.role === 'owner');
  const busy = loading || uploading || requestingErasure;
  const panelsReady = !loading && !requestingErasure;

  const fail = useCallback((err: unknown) => {
    if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
    else {
      if (err instanceof RequestError && err.code === 'forbidden') setRecords([]);
      setError(message(err));
    }
  }, [onExpired]);

  useEffect(() => {
    const controller = new AbortController();
    setRecords([]);
    setError('');
    setLoading(true);
    client.listRecordings(session, workspace.id, controller.signal)
      .then(items => { if (!controller.signal.aborted) setRecords(items); })
      .catch(err => { if (!controller.signal.aborted) fail(err); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [client, session, workspace.id, refresh, fail]);
  useEffect(() => () => {
    uploadRequest.current?.abort();
    erasureRequest.current?.abort();
  }, []);

  async function requestErasure(recording: Recording) {
    if (!canRequestErasure || loading || uploadRequest.current || erasureRequest.current ||
        recording.workspace_id !== workspace.id || !records.includes(recording)) return;
    if (!window.confirm(
      'Request permanent deletion of “' + recording.title + '” (' + recording.filename + ')?\n\n' +
      'If accepted, the recording, its analysis, and related version references become unavailable. ' +
      'Erasure of the original file is processed separately.',
    )) return;

    const controller = new AbortController();
    erasureRequest.current = controller;
    setRequestingErasure(true);
    setErasureError('');
    setNotice('');
    try {
      await client.requestRecordingErasure(session, workspace.id, recording.id, controller.signal);
      if (!controller.signal.aborted) {
        setNotice('Erasure requested. Physical erasure is processed separately.');
      }
    } catch (err) {
      if (controller.signal.aborted) return;
      if (err instanceof RequestError && err.code === 'unauthorized') {
        onExpired();
        return;
      }
      setErasureError(err instanceof RequestError && err.code === 'forbidden'
        ? 'This recording or deletion action is unavailable.'
        : 'The erasure request could not be confirmed. Check the refreshed library before trying again.');
    } finally {
      erasureRequest.current = null;
    }
    if (!controller.signal.aborted) {
      // Even a failed response may have followed revocation on the server.
      // Refresh the list and remount panels before displaying any new results.
      setLoading(true);
      setRequestingErasure(false);
      setRefresh(value => value + 1);
    }
  }

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (uploadRequest.current || erasureRequest.current || loading || !attested) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const file = fileInput.current?.files?.[0];
    if (!file) { setError('Choose a WAV recording first.'); return; }
    const controller = new AbortController();
    uploadRequest.current = controller;
    setUploading(true);
    setError('');
    setErasureError('');
    setNotice('');
    try {
      await client.uploadRecording(session, workspace.id, file, String(data.get('title') ?? ''), attested, controller.signal);
      if (!controller.signal.aborted) {
        form.reset();
        setAttested(false);
        setNotice('Recording saved. Retrieval requires completed analysis.');
        setRefresh(value => value + 1);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        // A failed or timed-out request may have reached the server. No
        // automatic retry; require fresh rights confirmation.
        setAttested(false);
        if (err instanceof RequestError && err.code === 'unavailable') {
          setNotice('Upload outcome not confirmed. Refresh recordings before retrying.');
        }
        fail(err);
      }
    } finally {
      uploadRequest.current = null;
      if (!controller.signal.aborted) setUploading(false);
    }
  }

  return <section className="panel recordings" aria-labelledby="recording-title">
    <div className="section-heading">
      <h2 id="recording-title">{workspace.name} recordings</h2>
      <button type="button" className="secondary" disabled={busy}
        onClick={() => { setNotice(''); setErasureError(''); setRefresh(value => value + 1); }}>Refresh recordings</button>
    </div>
    <p>Select only audio you are authorized to upload and analyze. WAV only, up to 20 MiB and five minutes. Recordings remain private.</p>
    <form onSubmit={upload}>
      <label>Recording title<input name="title" required maxLength={120} disabled={busy} /></label>
      <label>WAV recording<input ref={fileInput} type="file" accept=".wav,audio/wav,audio/x-wav" onChange={() => setAttested(false)} required disabled={busy} /></label>
      <label className="attestation"><input type="checkbox" checked={attested}
        onChange={event => setAttested(event.target.checked)} disabled={busy} required />
        I confirm I have the rights to upload and privately analyze this recording.</label>
      <button type="submit" disabled={busy || !attested}>{uploading ? 'Uploading…' : 'Upload recording'}</button>
    </form>
    {notice && <p role="status">{notice}</p>}
    {requestingErasure && <p role="status">Requesting erasure…</p>}
    {erasureError && <p role="alert" className="error">{erasureError}</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {loading ? <p role="status">Loading recordings…</p> :
      records.length ? <LibraryFilter key={workspace.id + ':' + refresh} workspaceId={workspace.id} records={records}
        onRequestErasure={canRequestErasure ? requestErasure : undefined} erasureDisabled={busy} /> :
          !error && <p>No recordings yet.</p>}
    {panelsReady && records.length > 0 && <AnalysisPanel key={"analysis:" + refresh} client={client} session={session}
      workspaceId={workspace.id} records={records} onExpired={onExpired} />}
    {panelsReady && records.length > 0 && <SearchPanel key={"search:" + refresh} client={client} session={session}
      workspaceId={workspace.id} records={records} onExpired={onExpired} />}
    {panelsReady && !error && <GraphPanel key={"graph:" + refresh} client={client} session={session}
      workspaceId={workspace.id} workspaceRole={workspace.role} records={records} onExpired={onExpired} />}
    {panelsReady && records.length > 1 && <ComparisonPanel key={"comparison:" + refresh} client={client} session={session}
      workspaceId={workspace.id} records={records} onExpired={onExpired} />}
  </section>;
}

function Workspaces({ client, session, onExpired }: { client: Client; session: Session; onExpired: () => void }) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [creating, setCreating] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const createRequest = useRef<AbortController | null>(null);

  const fail = useCallback((err: unknown) => {
    if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
    else setError(message(err));
  }, [onExpired]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    // Clear prior list before rechecking server permissions.
    setWorkspaces([]);
    client.listWorkspaces(session, controller.signal)
      .then(list => { if (!controller.signal.aborted) setWorkspaces(list); })
      .catch(err => { if (!controller.signal.aborted) fail(err); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [client, session, refresh, fail]);
  useEffect(() => () => createRequest.current?.abort(), []);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (createRequest.current || loading) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const controller = new AbortController();
    createRequest.current = controller;
    setCreating(true);
    setError('');
    try {
      await client.createWorkspace(session, String(data.get('name') ?? ''), controller.signal);
      if (!controller.signal.aborted) {
        form.reset();
        setRefresh(value => value + 1);
      }
    } catch (err) {
      if (!controller.signal.aborted) fail(err);
    } finally {
      createRequest.current = null;
      if (!controller.signal.aborted) setCreating(false);
    }
  }

  const selected = !loading && workspaces.find(item => item.id === selectedId);
  return <><section className="panel" aria-labelledby="workspace-title">
    <div className="section-heading">
      <h1 id="workspace-title">Your workspaces</h1>
      <button type="button" className="secondary" disabled={loading || creating} onClick={() => setRefresh(value => value + 1)}>Refresh</button>
    </div>
    <p>Workspaces are private. The server checks your membership for every request.</p>
    <form className="create" onSubmit={create}>
      <label>New workspace name<input name="name" required maxLength={120} disabled={loading || creating} /></label>
      <button disabled={loading || creating} type="submit">{creating ? 'Creating…' : 'Create workspace'}</button>
    </form>
    {error && <p role="alert" className="error">{error}</p>}
    {loading ? <p role="status">Loading workspaces…</p> :
      workspaces.length ? <ul className="workspace-list">{workspaces.map(item =>
        <li key={item.id}><button type="button" className="secondary" aria-pressed={selectedId === item.id}
          onClick={() => setSelectedId(item.id)}>{item.name}</button></li>)}</ul> :
      !error && <p>No workspaces yet.</p>}
  </section>
  {selected && (selected.role === 'owner' || selected.role === undefined) &&
    <MemberPanel key={'members:' + selected.id + ':' + refresh} client={client} session={session} workspaceId={selected.id} onExpired={onExpired} />}
  {selected && <Recordings key={selected.id + ":" + refresh} client={client} session={session} workspace={selected} onExpired={onExpired} />}
  </>;
}

export default function App({ client }: { client: Client }) {
  const [session, setSession] = useState<Session | null>(null);
  const [notice, setNotice] = useState('');
  const [signingOut, setSigningOut] = useState(false);
  const logout = useRef<AbortController | null>(null);
  useEffect(() => () => logout.current?.abort(), []);
  const expired = useCallback(() => {
    setSession(null);
    setNotice('Your session ended. Sign in again to continue.');
  }, []);
  useEffect(() => {
    if (!session) return;
    const ms = Math.max(0, session.expiresAt - Date.now());
    const timer = window.setTimeout(expired, ms);
    // Recheck on focus in case a suspended browser delayed the timer.
    const check = () => { if (Date.now() >= session.expiresAt) expired(); };
    window.addEventListener('focus', check);
    document.addEventListener('visibilitychange', check);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('focus', check);
      document.removeEventListener('visibilitychange', check);
    };
  }, [session, expired]);

  function signedIn(value: Session) {
    setNotice('');
    setSession(value);
  }
  async function signOut() {
    if (!session || logout.current) return;
    const current = session;
    const controller = new AbortController();
    logout.current = controller;
    // Clear immediately, irrespective of provider response.
    setSession(null);
    setSigningOut(true);
    setNotice('');
    try {
      await client.signOut(current, controller.signal);
      if (!controller.signal.aborted) setNotice('Signed out.');
    } catch {
      if (!controller.signal.aborted) setNotice('Local session cleared. Provider sign-out could not be confirmed.');
    } finally {
      logout.current = null;
      if (!controller.signal.aborted) setSigningOut(false);
    }
  }

  return <>
    <header><div className="brand"><span aria-hidden="true" className="mark">EG</span> EchoGraph</div>
      {session && <button type="button" className="secondary" onClick={signOut}>Sign out</button>}
    </header>
    <main>
      {notice && <p role="status" className="notice">{notice}</p>}
      {signingOut ? <p role="status">Signing out…</p> :
        session ? <Workspaces client={client} session={session} onExpired={expired} /> :
          <SignIn client={client} signedIn={signedIn} />}
    </main>
  </>;
}
