import { describe, expect, it, vi } from 'vitest';
import { makeClient, readConfig, RequestError } from '../src/api';
import { rankedPassage } from './passageFixture';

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

describe('workspace membership requests', () => {
  const member = {user_id: 'a2719daf-bc2f-49cf-b40c-bd2d4fef7504', role: 'viewer', active: true};
  const path = `http://localhost:8000/api/workspaces/${workspace.id}/members`;

  it('uses bearer-authenticated scoped requests and expects an empty 204 for revocation', async () => {
    const controller = new AbortController();
    const get = mockSend([member]);
    const post = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) => new Response(null, {status: 204}));
    await expect(makeClient(config, get, now).listWorkspaceMembers(session, workspace.id, controller.signal)).resolves.toEqual([member]);
    await expect(makeClient(config, post, now).revokeWorkspaceMember(session, workspace.id, member.user_id, controller.signal)).resolves.toBeUndefined();
    const options = {cache: 'no-store', credentials: 'omit', headers: {Authorization: `Bearer ${session.accessToken}`, Accept: 'application/json'}};
    expect(get).toHaveBeenCalledWith(path, expect.objectContaining({...options, method: 'GET'}));
    expect(post).toHaveBeenCalledWith(`${path}/${member.user_id}/revoke`, expect.objectContaining({...options, method: 'POST'}));
    expect(post.mock.calls[0][1]?.body).toBeUndefined();
    controller.abort();
    expect(post.mock.calls[0][1]?.signal?.aborted).toBe(true);
  });

  it('rejects invalid scopes, malformed lists and unconfirmed revocation', async () => {
    const send = mockSend([member]);
    const client = makeClient(config, send, now);
    await expect(client.listWorkspaceMembers(session, '../members')).rejects.toMatchObject({code: 'invalid'});
    await expect(client.revokeWorkspaceMember(session, workspace.id, '../member')).rejects.toMatchObject({code: 'invalid'});
    expect(send).not.toHaveBeenCalled();
    for (const body of [member, [{...member, email: 'hidden@example.test'}], [{...member, role: 'admin'}],
      [{...member, active: 'true'}], [member, {...member, user_id: member.user_id.toUpperCase()}]]) {
      await expect(makeClient(config, mockSend(body), now).listWorkspaceMembers(session, workspace.id))
        .rejects.toMatchObject({code: 'unavailable'});
    }
    await expect(client.revokeWorkspaceMember(session, workspace.id, member.user_id)).rejects.toMatchObject({code: 'unavailable'});
  });

  it.each([[404, 'forbidden'], [401, 'unauthorized']])('maps status %i for both operations', async (status, code) => {
    const client = makeClient(config, mockSend({subject: member.user_id}, status), now);
    for (const operation of [
      client.listWorkspaceMembers(session, workspace.id),
      client.revokeWorkspaceMember(session, workspace.id, member.user_id),
    ]) {
      await expect(operation).rejects.toMatchObject({code});
    }
  });
});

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
  it('preserves workspace roles when the server supplies them, without inferring roles', async () => {
    const owner = { ...workspace, role: 'owner' };
    const viewer = { ...workspace, role: 'viewer' };
    const invalid = { ...workspace, role: 'admin' };
    const client = makeClient(config, mockSend([workspace, owner, viewer, invalid]), now);
    expect(await client.listWorkspaces(session)).toEqual([workspace, owner, viewer, { ...workspace, role: 'unknown' }]);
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

describe('workspace recording requests', () => {
  const recording = {
    id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspace.id,
    filename: 'Test & take.wav', title: 'Calibration', content_type: 'audio/wav',
    size_bytes: 4, duration_seconds: 0.5, sample_rate: 8000, channels: 1,
    codec: 'pcm_s16le', format: 'wav', created_at: '2026-12-26T00:00:00Z',
  };
  const file = () => new File([new Uint8Array(4)], recording.filename, { type: 'audio/wav' });

  it('uploads only authorized raw bytes and encoded metadata to the selected workspace', async () => {
    const send = mockSend(recording, 201);
    const blob = file();
    expect(await makeClient(config, send, now).uploadRecording(session, workspace.id, blob, ' Calibration ', true)).toEqual(recording);
    expect(send.mock.calls[0]).toEqual([
      'http://localhost:8000/api/workspaces/' + workspace.id + '/recordings',
      expect.objectContaining({
        method: 'POST', body: blob, cache: 'no-store', redirect: 'error', credentials: 'omit',
        headers: { Authorization: 'Bearer ' + session.accessToken, 'Content-Type': 'audio/wav',
          'X-Recording-Filename': 'Test%20%26%20take.wav', 'X-Recording-Title': 'Calibration',
          'X-Recording-Authorized': 'true' },
      }),
    ]);
  });

  it('rejects missing attestation, bad format, oversized file and invalid path before sending', async () => {
    const send = mockSend(recording, 201);
    const client = makeClient(config, send, now);
    await expect(client.uploadRecording(session, workspace.id, file(), 'Calibration', false)).rejects.toMatchObject({ code: 'invalid' });
    await expect(client.uploadRecording(session, '../outside', file(), 'Calibration', true)).rejects.toMatchObject({ code: 'invalid' });
    await expect(client.uploadRecording(session, workspace.id, new File(['x'], 'file.mp3'), 'Calibration', true)).rejects.toMatchObject({ code: 'invalid' });
    await expect(client.uploadRecording(session, workspace.id, new File([], 'empty.wav'), 'Calibration', true)).rejects.toMatchObject({ code: 'invalid' });
    const large = new File([new Uint8Array(20 * 1024 * 1024 + 1)], 'large.wav');
    await expect(client.uploadRecording(session, workspace.id, large, 'Calibration', true)).rejects.toMatchObject({ code: 'too_large' });
    expect(send).not.toHaveBeenCalled();
  });

  it('uses exact GET destination and rejects another workspace or malformed data', async () => {
    const send = mockSend([recording]);
    expect(await makeClient(config, send, now).listRecordings(session, workspace.id)).toEqual([recording]);
    expect(send.mock.calls[0]).toEqual([
      'http://localhost:8000/api/workspaces/' + workspace.id + '/recordings',
      expect.objectContaining({ method: 'GET', headers: { Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json' } }),
    ]);
    for (const item of [{ ...recording, workspace_id: 'bad' }, { ...recording, duration_seconds: -1 }]) {
      await expect(makeClient(config, mockSend([item]), now).listRecordings(session, workspace.id)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('handles recording conflict and access errors without leaking upstream messages', async () => {
    for (const [status, code] of [[404, 'forbidden'], [409, 'conflict'], [413, 'too_large'], [415, 'invalid']] as const) {
      const error = await makeClient(config, mockSend({ detail: 'private-detail' }, status), now)
        .uploadRecording(session, workspace.id, file(), 'Calibration', true).catch(e => e);
      expect(error).toMatchObject({ code });
      expect(error.message).not.toContain('private-detail');
    }
  });

  it('sends an authenticated bodyless DELETE and accepts only the erasure-request acknowledgement', async () => {
    const send = mockSend({ status: 'erasure_requested' }, 202);
    const client = makeClient(config, send, now);
    await expect(client.requestRecordingErasure(session, workspace.id, recording.id)).resolves.toBeUndefined();
    expect(send.mock.calls[0]).toEqual([
      'http://localhost:8000/api/workspaces/' + workspace.id + '/recordings/' + recording.id,
      expect.objectContaining({ method: 'DELETE', cache: 'no-store', redirect: 'error', credentials: 'omit',
        headers: { Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json' } }),
    ]);
    expect(send.mock.calls[0][1]).not.toHaveProperty('body');
    for (const [status, body] of [
      [200, { status: 'erasure_requested' }],
      [202, { status: 'erased' }],
      [202, { status: 'erasure_requested', object_key: 'private' }],
    ] as const) {
      await expect(makeClient(config, mockSend(body, status), now).requestRecordingErasure(session, workspace.id, recording.id))
        .rejects.toMatchObject({ code: 'unavailable' });
    }
  });

  it('rejects erasure outside loopback, invalid targets, expired sessions and missing access', async () => {
    const send = mockSend({ status: 'erasure_requested' }, 202);
    const remote = makeClient({ ...config, apiOrigin: 'https://api.example.test' }, send, now);
    await expect(remote.requestRecordingErasure(session, workspace.id, recording.id)).rejects.toMatchObject({ code: 'forbidden' });
    const client = makeClient(config, send, now);
    await expect(client.requestRecordingErasure(session, workspace.id, '../outside')).rejects.toMatchObject({ code: 'invalid' });
    await expect(client.requestRecordingErasure({ ...session, expiresAt: now() }, workspace.id, recording.id))
      .rejects.toMatchObject({ code: 'unauthorized' });
    expect(send).not.toHaveBeenCalled();
    const denied = makeClient(config, mockSend({ detail: 'private-detail' }, 404), now);
    await expect(denied.requestRecordingErasure(session, workspace.id, recording.id))
      .rejects.toMatchObject({ code: 'forbidden', message: 'This workspace or action is not available to you.' });
  });
});

describe('private whole-recording retrieval', () => {
  const source = '24bbc127-9798-43fd-8469-90aa513ecaed';
  const candidate = '2d229f11-ff05-4444-95b5-9ff6453db123';
  const options = {component: 'acoustic' as const, limit: 5, transposition_invariant: false};
  const result = {status: 'ranked', component: 'acoustic', transposition_invariant: false,
    source_span_seconds: [0, .5], matches: [{recording_id: candidate, analysis_span_seconds: [0, .5],
      selected_distance: .25, evidence: {version: 'acoustic-pitch-class-v1', acoustic_distance: .25,
        pitch_class_distance: null, candidate_rotation: null}}],
    limitations: ['whole_analyzed_recording_not_matched_passage', 'indexed_candidates_only',
      'acoustic_statistics_and_optional_unordered_pitch_classes', 'distances_not_calibrated_match_confidence']};
  const base = 'http://localhost:8000/api/workspaces/' + workspace.id + '/recordings/' + source;
  it('uses authenticated no-store requests with empty index body and bounded search query', async () => {
    const send = mockSend(result);
    const client = makeClient(config, send, now);
    expect(await client.searchRecording(session, workspace.id, source, options)).toEqual(result);
    expect(send.mock.calls[0]).toEqual([base + '/similar?component=acoustic&limit=5&transposition_invariant=false',
      expect.objectContaining({method: 'GET', cache: 'no-store', credentials: 'omit', redirect: 'error',
        headers: {Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json'}})]);
    const index = vi.fn(async (_url: string | URL | Request, _init?: RequestInit) => new Response(null, {status: 204}));
    await makeClient(config, index, now).indexRecording(session, workspace.id, source);
    expect(index.mock.calls[0]).toEqual([base + '/retrieval-index', expect.objectContaining({method: 'POST',
      cache: 'no-store', headers: {Authorization: 'Bearer ' + session.accessToken}})]);
    expect(index.mock.calls[0][1]?.body).toBeUndefined();
  });
  it('rejects malformed result envelopes and unsafe match data', async () => {
    const match = result.matches[0];
    for (const body of [
      {...result, component: 'pitch_class'}, {...result, raw_audio: 'private'},
      {...result, source_span_seconds: [1, 2]}, {...result, matches: [match, match]},
      {...result, matches: [{...match, recording_id: source}]},
      {...result, matches: [{...match, selected_distance: -1}]},
      {...result, matches: [{...match, selected_distance: .8}]},
      {...result, matches: [{...match, evidence: {...match.evidence, secret: 'private'}}]},
      {...result, matches: [{...match, evidence: {...match.evidence, candidate_rotation: 1}}]},
    ]) {
      await expect(makeClient(config, mockSend(body), now).searchRecording(session, workspace.id, source, options))
        .rejects.toMatchObject({code: 'unavailable'});
    }
  });
  it('rejects invalid ids/options and expired sessions before any network request; maps 404 safely', async () => {
    const send = mockSend(result);
    const client = makeClient(config, send, now);
    await expect(client.searchRecording(session, workspace.id, '../private', options)).rejects.toMatchObject({code: 'invalid'});
    await expect(client.searchRecording(session, workspace.id, source, {...options, limit: 11})).rejects.toMatchObject({code: 'invalid'});
    await expect(client.searchRecording(session, workspace.id, source, {...options, transposition_invariant: true})).rejects.toMatchObject({code: 'invalid'});
    await expect(client.indexRecording({...session, expiresAt: 0}, workspace.id, source)).rejects.toMatchObject({code: 'unauthorized'});
    expect(send).not.toHaveBeenCalled();
    await expect(makeClient(config, mockSend({detail:'private'}, 404), now).searchRecording(session, workspace.id, source, options))
      .rejects.toMatchObject({code: 'forbidden'});
  });
});

describe('private passage search', () => {
  const source = '24bbc127-9798-43fd-8469-90aa513ecaed';
  const candidate = '2d229f11-ff05-4444-95b5-9ff6453db123';
  const result = rankedPassage(candidate);
  const run = (body: unknown, limit = 5) =>
    makeClient(config, mockSend(body), now).searchPassages(session, workspace.id, source, limit);

  it('sends only the scoped bearer GET and forwards cancellation', async () => {
    const send = mockSend(result);
    const controller = new AbortController();
    const client = makeClient(config, send, now);
    expect(await client.searchPassages(session, workspace.id, source, 5, controller.signal)).toEqual(result);
    expect(send).toHaveBeenCalledExactlyOnceWith(
      config.apiOrigin + '/api/workspaces/' + workspace.id + '/recordings/' + source + '/passages?limit=5',
      expect.objectContaining({method: 'GET', cache: 'no-store', credentials: 'omit', redirect: 'error',
        referrerPolicy: 'no-referrer', headers: {Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json'}}),
    );
    const init = send.mock.calls[0][1]!;
    expect(init.body).toBeUndefined();
    controller.abort();
    expect(init.signal?.aborted).toBe(true);
  });

  it.each(['insufficient_query_evidence', 'no_comparable_passages'])('accepts %s without matches', async status => {
    const abstention = {...result, status, matches: []};
    await expect(run(abstention)).resolves.toEqual(abstention);
  });

  it('rejects unsafe fields, invalid alignment, and inconsistent result scope', async () => {
    const match = result.matches[0];
    const second = {...match, recording_id: '7d229f11-ff05-4444-95b5-9ff6453db123'};
    const abstained = {...match.alignment, status: 'abstained', reason: 'insufficient_periodic_observations',
      source_span: null, candidate_span: null, source_coverage: null, candidate_coverage: null,
      pitch_error_cents: null, matched_observations: 0, unmatched_source_before: null,
      unmatched_source_after: null, unmatched_candidate_before: null, unmatched_candidate_after: null};
    for (const body of [
      {...result, status: 'source_unavailable'}, {...result, matches: []},
      {...result, status: 'no_comparable_passages'}, {...result, limitations: ['unsupported']},
      {...result, raw_observations: []}, {...result, matches: [match, second]},
      {...result, matches: [{...match, job_id: 'private'}]},
      {...result, matches: [{...match, recording_id: source.toUpperCase()}]},
      {...result, matches: [{...match, recording_id: '../private'}]},
      {...result, matches: [{...match, alignment: abstained}]},
      {...result, matches: [{...match, alignment: {...match.alignment, candidate_span: {start_seconds: 5, end_seconds: 1}}}]},
      {...result, matches: [{...match, alignment: {...match.alignment, private_trace: []}}]},
    ]) await expect(run(body, 1)).rejects.toMatchObject({code: 'unavailable'});
    await expect(run({...result, matches: [match, {...match, recording_id: candidate.toUpperCase()}]}))
      .rejects.toMatchObject({code: 'unavailable'});
  });

  it('rejects invalid scope, unsupported limits and expired sessions before sending', async () => {
    const send = mockSend(result);
    const client = makeClient(config, send, now);
    for (const limit of [0, 11, 1.5, NaN]) {
      await expect(client.searchPassages(session, workspace.id, source, limit)).rejects.toMatchObject({code: 'invalid'});
    }
    await expect(client.searchPassages(session, workspace.id, '../private', 5)).rejects.toMatchObject({code: 'invalid'});
    await expect(client.searchPassages(session, '../private', source, 5)).rejects.toMatchObject({code: 'invalid'});
    await expect(client.searchPassages({...session, expiresAt: 0}, workspace.id, source, 5))
      .rejects.toMatchObject({code: 'unauthorized'});
    expect(send).not.toHaveBeenCalled();
  });

  it.each([[401, 'unauthorized'], [404, 'forbidden'], [429, 'rate_limited'], [503, 'unavailable']] as const)
  ('sanitizes HTTP %s errors', async (status, code) => {
    const client = makeClient(config, mockSend({detail: 'secret diagnostic'}, status), now);
    const search = client.searchPassages(session, workspace.id, source, 5);
    await expect(search).rejects.toMatchObject({code});
    await expect(search).rejects.not.toThrow('secret diagnostic');
  });
});

describe('analysis lifecycle requests', () => {
  const rid = '24bbc127-9798-43fd-8469-90aa513ecaed';
  const job = {id: 'bddf100d-1111-4222-8333-123456789abc', workspace_id: workspace.id,
    recording_id: rid, status: 'queued', attempts: 0, failure_code: null,
    created_at: '2026-12-26T00:00:00Z', updated_at: '2026-12-26T00:00:00Z'};
  it('explicitly enqueues and reads status with scoped bearer requests', async () => {
    const send = mockSend(job, 202);
    expect(await makeClient(config, send, now).enqueueAnalysis(session, workspace.id, rid)).toEqual(job);
    expect(send.mock.calls[0]).toEqual([
      `http://localhost:8000/api/workspaces/${workspace.id}/recordings/${rid}/analysis`,
      expect.objectContaining({method: 'POST', cache: 'no-store', redirect: 'error',
        headers: {Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json'}}),
    ]);
    const get = mockSend(job);
    expect(await makeClient(config, get, now).getAnalysisStatus(session, workspace.id, rid)).toEqual(job);
    expect(get.mock.calls[0][1]?.method).toBe('GET');
  });
  it('rejects unrelated, malformed and unexpectedly extended responses', async () => {
    for (const row of [{...job, workspace_id: rid}, {...job, recording_id: workspace.id},
      {...job, attempts: 4}, {...job, status: 'complete'}, {...job, token: 'discard'}, {...job, failure_code: 'unknown'},
      {...job, updated_at: '2000-01-01T00:00:00Z'}]) {
      await expect(makeClient(config, mockSend(row), now).getAnalysisStatus(session, workspace.id, rid))
        .rejects.toMatchObject({code: 'unavailable'});
    }
  });
  it('rejects unknown or denied jobs without leaking response data', async () => {
    const send = mockSend({detail: 'hidden'}, 404);
    await expect(makeClient(config, send, now).getAnalysisStatus(session, workspace.id, rid))
      .rejects.toMatchObject({code: 'forbidden'});
    await expect(makeClient(config, send, now).enqueueAnalysis(session, workspace.id, '../bad'))
      .rejects.toMatchObject({code: 'invalid'});
    expect(send).toHaveBeenCalledTimes(1);
  });
});

describe('private graph HTTP boundary', () => {
  const project='20000000-1000-4000-8000-100000000001';
  const idea='20000000-1000-4000-8000-100000000002';
  const a='20000000-1000-4000-8000-100000000003';
  const b='20000000-1000-4000-8000-100000000004';
  const ra='20000000-1000-4000-8000-100000000005';
  const rb='20000000-1000-4000-8000-100000000006';
  const snapshot={versions:[{version_id:a,recording_id:ra},{version_id:b,recording_id:rb}],
    links:[{parent_id:a,child_id:b,state:'manual'}]};
  it('uses scoped authenticated paths and explicit mutation fields', async () => {
    const send=mockSend({id:project,name:'Test project'},201);
    expect(await makeClient(config,send,now).createProject(session,workspace.id,' Test project ')).toEqual({id:project,name:'Test project'});
    expect(send.mock.calls[0]).toEqual([`http://localhost:8000/api/workspaces/${workspace.id}/projects`,
      expect.objectContaining({method:'POST',body:JSON.stringify({name:'Test project'}),
        headers:expect.objectContaining({Authorization:'Bearer '+session.accessToken}),cache:'no-store',redirect:'error'})]);
    const get=mockSend(snapshot);
    expect(await makeClient(config,get,now).getVersionGraph(session,workspace.id,project,idea)).toEqual(snapshot);
    expect(get.mock.calls[0][0]).toBe(`http://localhost:8000/api/workspaces/${workspace.id}/projects/${project}/ideas/${idea}/versions`);
    const link=vi.fn(async()=>new Response(null,{status:204}));
    await makeClient(config,link,now).linkVersions(session,workspace.id,project,idea,a,b);
    expect(link).toHaveBeenCalledWith(expect.stringMatching(/\/links$/),expect.objectContaining({body:JSON.stringify({parent_id:a,child_id:b})}));
  });
  it('rejects dangling, cyclic, duplicate, nonmanual or extra graph fields', async () => {
    for (const bad of [
      {...snapshot,links:[{parent_id:a,child_id:idea,state:'manual'}]},
      {...snapshot,links:[...snapshot.links,{parent_id:b,child_id:a,state:'manual'}]},
      {...snapshot,links:[...snapshot.links,...snapshot.links]},
      {...snapshot,links:[{parent_id:a,child_id:b,state:'suggested'}]},
      {...snapshot,internal:'unexpected'},
      {...snapshot,versions:[snapshot.versions[0],snapshot.versions[0]]},
    ]) await expect(makeClient(config,mockSend(bad),now).getVersionGraph(session,workspace.id,project,idea)).rejects.toMatchObject({code:'unavailable'});
  });
  it('rejects invalid graph scope or missing access without exposing provider error', async () => {
    const send=mockSend({detail:'private error'},404);
    const client=makeClient(config,send,now);
    await expect(client.getVersionGraph(session,workspace.id,'../bad',idea)).rejects.toMatchObject({code:'invalid'});
    await expect(client.linkVersions(session,workspace.id,project,idea,a,a)).rejects.toMatchObject({code:'invalid'});
    await expect(client.listProjects(session,workspace.id)).rejects.toMatchObject({code:'forbidden'});
    expect(send).toHaveBeenCalledTimes(1);
  });
  it('reads, sets and clears a preferred take using only the scoped version ID', async () => {
    const path = `http://localhost:8000/api/workspaces/${workspace.id}/projects/${project}/ideas/${idea}/preferred-take`;
    const controller = new AbortController();
    const get = mockSend({version_id: a});
    expect(await makeClient(config, get, now).getPreferredTake(session, workspace.id, project, idea, controller.signal))
      .toEqual({version_id: a});
    expect(get).toHaveBeenCalledWith(path, expect.objectContaining({method: 'GET', cache: 'no-store', signal: expect.any(AbortSignal),
      headers: expect.objectContaining({Authorization: 'Bearer ' + session.accessToken})}));
    expect(get.mock.calls[0][1]?.body).toBeUndefined();
    for (const version_id of [a, null]) {
      const post = mockSend({version_id});
      expect(await makeClient(config, post, now).setPreferredTake(session, workspace.id, project, idea, version_id,
        controller.signal)).toEqual({version_id});
      expect(post).toHaveBeenCalledWith(path, expect.objectContaining({method: 'POST', cache: 'no-store',
        signal: expect.any(AbortSignal), body: JSON.stringify({version_id}), headers: expect.objectContaining({
          Authorization: 'Bearer ' + session.accessToken, 'Content-Type': 'application/json'})}));
    }
    controller.abort();
    expect(get.mock.calls[0][1]?.signal?.aborted).toBe(true);
  });
  it('fails closed for invalid preferred-take inputs, responses or confirmations', async () => {
    const send = mockSend({version_id: a});
    const client = makeClient(config, send, now);
    await expect(client.getPreferredTake(session, workspace.id, project, '../other')).rejects.toMatchObject({code: 'invalid'});
    await expect(client.setPreferredTake(session, workspace.id, project, idea, 'invalid')).rejects.toMatchObject({code: 'invalid'});
    expect(send).not.toHaveBeenCalled();
    for (const body of [{}, {version_id: 'invalid'}, {version_id: a, private: 'redacted'}, null]) {
      await expect(makeClient(config, mockSend(body), now).getPreferredTake(session, workspace.id, project, idea))
        .rejects.toMatchObject({code: 'unavailable'});
    }
    await expect(client.setPreferredTake(session, workspace.id, project, idea, b)).rejects.toMatchObject({code: 'unavailable'});
    await expect(client.setPreferredTake(session, workspace.id, project, idea, null)).rejects.toMatchObject({code: 'unavailable'});
  });
  it('rejects cross-recording add response and duplicate named resources', async () => {
    await expect(makeClient(config,mockSend({version_id:a,recording_id:rb},201),now)
      .addVersion(session,workspace.id,project,idea,ra)).rejects.toMatchObject({code:'unavailable'});
    await expect(makeClient(config,mockSend([{id:project,name:'A'},{id:project,name:'B'}]),now)
      .listProjects(session,workspace.id)).rejects.toMatchObject({code:'unavailable'});
  });
  it('comparison uses exact scoped GET and rejects malformed responses or identical source', async () => {
    const send=mockSend({unexpected:'private'});
    const client=makeClient(config,send,now);
    await expect(client.compareRecordings(session,workspace.id,ra,ra)).rejects.toMatchObject({code:'invalid'});
    await expect(client.compareRecordings(session,workspace.id,ra,rb)).rejects.toMatchObject({code:'unavailable'});
    expect(send).toHaveBeenCalledTimes(1);
    expect(send.mock.calls[0]).toEqual([`http://localhost:8000/api/workspaces/${workspace.id}/recordings/${ra}/compare/${rb}`,
      expect.objectContaining({method:'GET',cache:'no-store',headers:expect.objectContaining({Authorization:'Bearer '+session.accessToken})})]);
  });
});
