import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { RequestError } from './api';
import type { Client, Session, Workspace } from './api';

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

function Workspaces({ client, session, onExpired }: { client: Client; session: Session; onExpired: () => void }) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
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

  return <section className="panel" aria-labelledby="workspace-title">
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
        <li key={item.id}>{item.name}</li>)}</ul> :
      !error && <p>No workspaces yet.</p>}
  </section>;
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
