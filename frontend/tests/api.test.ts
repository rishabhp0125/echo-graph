import { describe, expect, it, vi } from 'vitest';
import { makeClient, readConfig, RequestError } from '../src/api';

const env = {
  VITE_API_URL: 'http://localhost:8000',
  VITE_SUPABASE_URL: 'https://auth.example.test',
  VITE_SUPABASE_PUBLISHABLE_KEY: 'sb_publishable_noncredential',
};
const config = readConfig(env);
const now = () => 10_000;
const session = { accessToken: 'header.payload.signature', expiresAt: 100_000 };
const workspace = { id: 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Workspace' };
const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
function mockSend(body: unknown, status = 200) {
  return vi.fn(async (_url: string | URL | Request, _init?: RequestInit) => reply(body, status));
}

describe('public config', () => {
  it('accepts public keys and loopback API only', () => {
    expect(config).toEqual({
      apiOrigin: 'http://localhost:8000', supabaseOrigin: 'https://auth.example.test',
      publishableKey: 'sb_publishable_noncredential',
    });
    expect(() => readConfig({ ...env, VITE_API_URL: 'http://example.test' })).toThrow();
    expect(() => readConfig({ ...env, VITE_SUPABASE_URL: 'http://localhost' })).toThrow();
  });
  it('rejects credentials, non-origin URLs and secret keys', () => {
    for (const url of ['https://user:pass@example.test', 'https://example.test/path',
      'https://example.test/?x=y', 'https://example.test/#hash', 'file:///etc/passwd']) {
      expect(() => readConfig({ ...env, VITE_API_URL: url })).toThrow();
    }
    const jwt = (role: string) => 'e30.' + btoa(JSON.stringify({ role })).replace(/=+$/, '') + '.signature';
    for (const key of ['sb_secret_placeholder', jwt('service_role'), '', 'anything']) {
      expect(() => readConfig({ ...env, VITE_SUPABASE_PUBLISHABLE_KEY: key })).toThrow();
    }
    expect(readConfig({ ...env, VITE_SUPABASE_PUBLISHABLE_KEY: jwt('anon') }).publishableKey).toBe(jwt('anon'));
  });
});

describe('session and workspace requests', () => {
  it('uses exact auth destination, discards refresh token and avoids credentials storage', async () => {
    const send = mockSend({ access_token: session.accessToken, refresh_token: 'discarded', expires_in: 3600, user: { id: 'discarded' } });
    const client = makeClient(config, send, now);
    expect(await client.signIn(' sample@example.test ', 'test-password')).toEqual({
      accessToken: session.accessToken, expiresAt: 3_610_000,
    });
    const [url, init] = send.mock.calls[0];
    expect(url).toBe('https://auth.example.test/auth/v1/token?grant_type=password');
    expect(init).toMatchObject({
      method: 'POST', credentials: 'omit', redirect: 'error', cache: 'no-store',
      referrerPolicy: 'no-referrer',
      headers: { apikey: config.publishableKey, 'Content-Type': 'application/json' },
    });
    expect(JSON.parse(init?.body as string)).toEqual({ email: 'sample@example.test', password: 'test-password' });
  });
  it('rejects invalid auth response and never echoes server error payload', async () => {
    for (const body of [{ access_token: 'bad\r\ntoken', expires_in: 3600 }, { access_token: 'token', expires_in: 0 },
      { access_token: 'token', expires_in: 99_999 }, { expires_in: 3600 }]) {
      await expect(makeClient(config, mockSend(body), now).signIn('sample@example.test', 'pw')).rejects.toMatchObject({ code: 'unavailable' });
    }
    const error = await makeClient(config, mockSend({ detail: 'sensitive-upstream-message' }, 400), now)
      .signIn('sample@example.test', 'pw').catch(e => e);
    expect(error).toBeInstanceOf(RequestError);
    expect(error.message).not.toContain('sensitive-upstream');
  });
  it('sends only bearer token to the API, and only workspace name in a create payload', async () => {
    const send = mockSend(workspace, 201);
    expect(await makeClient(config, send, now).createWorkspace(session, ' Workspace ')).toEqual(workspace);
    const [url, init] = send.mock.calls[0];
    expect(url).toBe('http://localhost:8000/api/workspaces');
    expect(init?.headers).toEqual({ Authorization: 'Bearer ' + session.accessToken, 'Content-Type': 'application/json' });
    expect(JSON.parse(init?.body as string)).toEqual({ name: 'Workspace' });
    expect(await makeClient(config, mockSend([workspace]), now).listWorkspaces(session)).toEqual([workspace]);
  });
  it('never sends expired session, invalid workspace name or malformed token', async () => {
    const send = mockSend([]);
    const client = makeClient(config, send, now);
    await expect(client.listWorkspaces({ ...session, expiresAt: now() })).rejects.toMatchObject({ code: 'unauthorized' });
    await expect(client.listWorkspaces({ ...session, accessToken: 'bad\ntoken' })).rejects.toMatchObject({ code: 'unauthorized' });
    await expect(client.createWorkspace(session, ' ')).rejects.toMatchObject({ code: 'invalid' });
    await expect(client.createWorkspace(session, 'x'.repeat(121))).rejects.toMatchObject({ code: 'invalid' });
    expect(send).not.toHaveBeenCalled();
  });
  it('handles malformed data, authorization, throttling and network failure safely', async () => {
    for (const [status, code] of [[401, 'unauthorized'], [429, 'rate_limited'], [500, 'unavailable']] as const) {
      await expect(makeClient(config, mockSend({}, status), now).listWorkspaces(session)).rejects.toMatchObject({ code });
    }
    await expect(makeClient(config, mockSend([{ id: 'not-a-uuid', name: 'Workspace' }]), now).listWorkspaces(session)).rejects.toMatchObject({ code: 'unavailable' });
    const send = vi.fn(async () => { throw new Error('private transport detail'); });
    await expect(makeClient(config, send, now).listWorkspaces(session)).rejects.toMatchObject({ code: 'unavailable' });
  });
  it('signs out only selected provider session', async () => {
    const send = mockSend({});
    await makeClient(config, send, now).signOut(session);
    expect(send.mock.calls[0]).toEqual([
      'https://auth.example.test/auth/v1/logout?scope=local',
      expect.objectContaining({
        method: 'POST', headers: { apikey: config.publishableKey, Authorization: 'Bearer ' + session.accessToken },
      }),
    ]);
  });
});
