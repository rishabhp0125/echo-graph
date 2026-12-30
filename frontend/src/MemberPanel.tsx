import {useLayoutEffect, useRef, useState} from 'react';
import {RequestError} from './api';
import type {Client, Session, WorkspaceMember} from './api';

type Props = {
  client: Pick<Client, 'listWorkspaceMembers' | 'revokeWorkspaceMember'>;
  session: Session; workspaceId: string; onExpired: () => void;
};

export default function MemberPanel({client, session, workspaceId, onExpired}: Props) {
  const [members, setMembers] = useState<WorkspaceMember[]>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [revoked, setRevoked] = useState(false);
  const active = useRef<AbortController | null>(null);

  useLayoutEffect(() => {
    setMembers(undefined);
    setBusy(false);
    setError('');
    setRevoked(false);
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [client, session, workspaceId]);

  async function request(member?: WorkspaceMember) {
    if (active.current) return;
    if (member && (!members?.includes(member) || !member.active || member.role === 'owner' ||
        !window.confirm(`Revoke workspace access for ${member.user_id} (${member.role})?`))) return;

    const controller = new AbortController();
    const {signal} = controller;
    active.current = controller;
    setBusy(true);
    setError('');
    setRevoked(false);
    let awaitingRevocation = !!member;
    try {
      if (member) {
        await client.revokeWorkspaceMember(session, workspaceId, member.user_id, signal);
        if (signal.aborted) return;
        awaitingRevocation = false;
        setRevoked(true);
      }
      setMembers(undefined);
      const result = await client.listWorkspaceMembers(session, workspaceId, signal);
      if (!signal.aborted) setMembers(result);
    } catch (err) {
      if (signal.aborted) return;
      setMembers(undefined);
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else if (err instanceof RequestError && err.code === 'forbidden') {
        setError('Workspace members or the requested action are unavailable.');
      } else if (awaitingRevocation) {
        setError('Revocation could not be confirmed. Load workspace members before trying again.');
      } else {
        setError('Workspace members could not be loaded. Try again.');
      }
    } finally {
      if (active.current === controller) active.current = null;
      if (!signal.aborted) setBusy(false);
    }
  }

  return <section className="panel" aria-labelledby="member-heading">
    <div className="section-heading">
      <h2 id="member-heading">Workspace members</h2>
      <button type="button" className="secondary" disabled={busy} onClick={() => void request()}>
        {members ? 'Reload workspace members' : 'Load workspace members'}
      </button>
    </div>
    {revoked && <p role="status">Workspace access revoked.</p>}
    {busy && <p role="status">Workspace membership request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {members && (members.length === 0 ? <p>No workspace members found.</p> :
      <ul>{members.map(member => <li key={member.user_id}>
        <span>{member.user_id}</span> · {member.role} · {member.active ? 'Active' : 'Inactive'}
        {member.active && member.role !== 'owner' && <button type="button" className="secondary" disabled={busy}
          aria-label={`Revoke access for ${member.user_id}`} onClick={() => void request(member)}>Revoke access</button>}
      </li>)}</ul>)}
  </section>;
}
