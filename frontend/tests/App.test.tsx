// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from '../src/App';
import { RequestError } from '../src/api';
import type { Client, Session, Workspace } from '../src/api';

const workspace = { id: 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Private workspace' };
function mockedClient() {
  const session: Session = { accessToken: 'test-access-token', expiresAt: Date.now() + 60_000 };
  return {
    signIn: vi.fn(async () => session),
    signOut: vi.fn(async () => {}),
    listWorkspaces: vi.fn(async (): Promise<Workspace[]> => [workspace]),
    createWorkspace: vi.fn(async () => ({ id: workspace.id, name: 'New workspace' })),
  } satisfies Client;
}
async function signIn() {
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'sample@example.test' } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'test-password' } });
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
  await screen.findByRole('heading', { name: 'Your workspaces' });
}
afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
});

describe('private workspace session', () => {
  it('starts signed out, logs in, lists permitted workspaces and stores no browser token', async () => {
    const client = mockedClient();
    render(<App client={client} />);
    expect(client.listWorkspaces).not.toHaveBeenCalled();
    await signIn();
    expect(await screen.findByText(workspace.name)).toBeTruthy();
    expect(client.signIn).toHaveBeenCalledWith('sample@example.test', 'test-password', expect.any(AbortSignal));
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    expect(screen.queryByText('test-access-token')).toBeNull();
  });
  it('clears the password input when login fails', async () => {
    const client = mockedClient();
    client.signIn.mockRejectedValueOnce(new RequestError('invalid'));
    render(<App client={client} />);
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'sample@example.test' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'bad-password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect((screen.getByLabelText('Password') as HTMLInputElement).value).toBe('');
  });
  it('rechecks the server after workspace creation rather than synthesizing a local list', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockResolvedValueOnce([workspace]).mockResolvedValueOnce([
      workspace, { id: '2d229f11-ff05-4444-95b5-9ff6453db123', name: 'New workspace' },
    ]);
    render(<App client={client} />);
    await signIn();
    await screen.findByText(workspace.name);
    fireEvent.change(screen.getByLabelText('New workspace name'), { target: { value: 'New workspace' } });
    fireEvent.click(screen.getByRole('button', { name: 'Create workspace' }));
    expect(await screen.findByText('New workspace')).toBeTruthy();
    expect(client.createWorkspace).toHaveBeenCalledTimes(1);
    expect(client.listWorkspaces).toHaveBeenCalledTimes(2);
  });
  it('clears list on sign-out even when provider logout fails', async () => {
    const client = mockedClient();
    client.signOut.mockRejectedValueOnce(new RequestError('unavailable'));
    render(<App client={client} />);
    await signIn();
    await screen.findByText(workspace.name);
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('heading', { name: 'Sign in' });
    expect(screen.queryByText(workspace.name)).toBeNull();
    expect(await screen.findByText('Local session cleared. Provider sign-out could not be confirmed.')).toBeTruthy();
  });
  it('returns to login after backend rejects identity', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockRejectedValueOnce(new RequestError('unauthorized'));
    render(<App client={client} />);
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'sample@example.test' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'test-password' } });
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await screen.findByText('Your session ended. Sign in again to continue.');
    expect(screen.queryByText(workspace.name)).toBeNull();
  });
  it('aborts the list request on logout and ignores a late response', async () => {
    const client = mockedClient();
    let resolve!: (value: Workspace[]) => void;
    client.listWorkspaces.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    render(<App client={client} />);
    await signIn();
    await waitFor(() => expect(client.listWorkspaces).toHaveBeenCalled());
    const [, signal] = client.listWorkspaces.mock.calls[0] as unknown as [Session, AbortSignal];
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('heading', { name: 'Sign in' });
    expect(signal.aborted).toBe(true);
    resolve([workspace]);
    expect(screen.queryByText(workspace.name)).toBeNull();
  });
});
