// Browser-only network boundary. The backend remains authoritative for access.
export type Workspace = Readonly<{ id: string; name: string }>;
export type Session = Readonly<{ accessToken: string; expiresAt: number }>;
export type Config = Readonly<{
  apiOrigin: string;
  supabaseOrigin: string;
  publishableKey: string;
}>;
export class RequestError extends Error {
  constructor(readonly code: 'invalid' | 'unauthorized' | 'rate_limited' | 'unavailable') {
    super({
      invalid: 'Check the information and try again.',
      unauthorized: 'Sign in again to continue.',
      rate_limited: 'Too many requests. Wait before trying again.',
      unavailable: 'The service is unavailable. Try again later.',
    }[code]);
  }
}

function origin(value: unknown, localHttp: boolean): string {
  try {
    if (typeof value !== 'string') throw new Error();
    const url = new URL(value);
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    if (
      (url.protocol !== 'https:' && !(localHttp && local && url.protocol === 'http:')) ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash
    ) throw new Error();
    return url.origin;
  } catch {
    throw new Error('Invalid service origin configuration.');
  }
}

function isPublicKey(key: unknown): key is string {
  if (typeof key !== 'string' || key.length > 4096) return false;
  if (/^sb_publishable_[A-Za-z0-9_-]+$/.test(key)) return true;
  // Legacy anon JWT: this checks key class to help prevent accidental exposure
  // of a service-role key. It is not JWT signature verification or authentication.
  try {
    const parts = key.split('.');
    if (parts.length !== 3 || !parts.every(part => /^[A-Za-z0-9_-]+$/.test(part))) return false;
    const payload = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
    return payload.role === 'anon';
  } catch {
    return false;
  }
}

export function readConfig(env: Record<string, unknown>): Config {
  const key = env.VITE_SUPABASE_PUBLISHABLE_KEY;
  if (!isPublicKey(key)) throw new Error('A Supabase public/anon key is required.');
  return {
    apiOrigin: origin(env.VITE_API_URL, true),
    supabaseOrigin: origin(env.VITE_SUPABASE_URL, false),
    publishableKey: key,
  };
}

function statusError(status: number): RequestError {
  if (status === 401 || status === 403) return new RequestError('unauthorized');
  if (status === 400 || status === 422) return new RequestError('invalid');
  if (status === 429) return new RequestError('rate_limited');
  return new RequestError('unavailable');
}
async function json(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    throw new RequestError('unavailable');
  }
}
function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function workspace(value: unknown): Workspace {
  if (!record(value) || typeof value.id !== 'string' ||
      !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(value.id) ||
      typeof value.name !== 'string' || value.name.length < 1) {
    throw new RequestError('unavailable');
  }
  return { id: value.id, name: value.name };
}
function token(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 8192 &&
    /^[\x21-\x7E]+$/.test(value);
}

export function makeClient(config: Config, send = fetch, now = Date.now) {
  async function request(url: string, init: RequestInit, signal?: AbortSignal) {
    const timeout = AbortSignal.timeout(15_000);
    try {
      const response = await send(url, {
        ...init,
        signal: signal ? AbortSignal.any([timeout, signal]) : timeout,
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
      });
      if (!response.ok) throw statusError(response.status);
      return response;
    } catch (error) {
      if (error instanceof RequestError) throw error;
      throw new RequestError('unavailable');
    }
  }
  function authorization(session: Session): string {
    if (!token(session.accessToken) || !Number.isFinite(session.expiresAt) ||
        session.expiresAt <= now()) throw new RequestError('unauthorized');
    return 'Bearer ' + session.accessToken;
  }
  return {
    async signIn(email: string, password: string, signal?: AbortSignal): Promise<Session> {
      if (!email.trim() || !password || email.length > 254 || password.length > 4096) {
        throw new RequestError('invalid');
      }
      const response = await request(config.supabaseOrigin + '/auth/v1/token?grant_type=password', {
        method: 'POST',
        headers: { apikey: config.publishableKey, 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), password }),
      }, signal);
      const value = await json(response);
      if (
        !record(value) || !token(value.access_token) ||
        typeof value.expires_in !== 'number' || !Number.isFinite(value.expires_in) ||
        value.expires_in <= 0 || value.expires_in > 86_400
      ) throw new RequestError('unavailable');
      // Intentionally discard refresh token; do not persist any user session.
      return { accessToken: value.access_token, expiresAt: now() + value.expires_in * 1000 };
    },
    async signOut(session: Session, signal?: AbortSignal): Promise<void> {
      await request(config.supabaseOrigin + '/auth/v1/logout?scope=local', {
        method: 'POST',
        headers: { apikey: config.publishableKey, Authorization: authorization(session) },
      }, signal);
    },
    async listWorkspaces(session: Session, signal?: AbortSignal): Promise<Workspace[]> {
      const response = await request(config.apiOrigin + '/api/workspaces', {
        method: 'GET',
        headers: { Authorization: authorization(session), Accept: 'application/json' },
      }, signal);
      const value = await json(response);
      if (!Array.isArray(value)) throw new RequestError('unavailable');
      return value.map(workspace);
    },
    async createWorkspace(session: Session, name: string, signal?: AbortSignal): Promise<Workspace> {
      const trimmed = name.trim();
      if (!trimmed || [...trimmed].length > 120 || trimmed.includes('\0')) throw new RequestError('invalid');
      const response = await request(config.apiOrigin + '/api/workspaces', {
        method: 'POST',
        headers: { Authorization: authorization(session), 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmed }),
      }, signal);
      return workspace(await json(response));
    },
  };
}
export type Client = ReturnType<typeof makeClient>;
