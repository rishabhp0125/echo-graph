// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import App from '../src/App';
import { makeClient, RequestError } from '../src/api';
import type { Client, Session, Workspace, WorkspaceMember, Recording, AnalysisJob, SearchOptions, SearchResult, PassageResult } from '../src/api';
import { rankedPassage } from './passageFixture';

const workspace = { id: 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Private workspace' };
const recording: Recording = {
  id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspace.id,
  filename: 'calibration.wav', title: 'Calibration', content_type: 'audio/wav',
  size_bytes: 4, duration_seconds: 0.5, sample_rate: 8000, channels: 1,
  codec: 'pcm_s16le', format: 'wav', created_at: '2026-12-26T00:00:00Z',
};
const job: AnalysisJob = {id:'bddf100d-1111-4222-8333-123456789abc', workspace_id:workspace.id, recording_id:recording.id,
  status:'queued', attempts:0, failure_code:null, created_at:'2026-12-26T00:00:00Z', updated_at:'2026-12-26T00:00:00Z'};
function mockedClient() {
  const session: Session = { accessToken: 'test-access-token', expiresAt: Date.now() + 60_000 };
  return {
    recordingErasureEnabled: true,
    signIn: vi.fn(async () => session),
    signOut: vi.fn(async () => {}),
    listWorkspaces: vi.fn(async (): Promise<Workspace[]> => [workspace]),
    listWorkspaceMembers: vi.fn(async (_session: Session, _workspaceId: string, _signal?: AbortSignal): Promise<WorkspaceMember[]> => []),
    revokeWorkspaceMember: vi.fn(async (_session: Session, _workspaceId: string, _userId: string, _signal?: AbortSignal) => {}),
    createWorkspace: vi.fn(async () => ({ id: workspace.id, name: 'New workspace' })),
    listRecordings: vi.fn(async (_session: Session, _workspaceId: string, _signal?: AbortSignal): Promise<Recording[]> => []),
    requestRecordingErasure: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _signal?: AbortSignal): Promise<void> => {}),
    enqueueAnalysis: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _signal?: AbortSignal): Promise<AnalysisJob> => job),
    getAnalysisStatus: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _signal?: AbortSignal): Promise<AnalysisJob> => job),
    listProjects: vi.fn(async () => []),
    createProject: vi.fn(async () => ({id:workspace.id,name:'Project'})),
    listIdeas: vi.fn(async () => []),
    createIdea: vi.fn(async () => ({id:workspace.id,name:'Idea'})),
    getVersionGraph: vi.fn(async () => ({versions:[],links:[]})),
    addVersion: vi.fn(async () => ({version_id:workspace.id,recording_id:recording.id})),
    linkVersions: vi.fn(async () => {}),
    listAnnotations: vi.fn(async () => []),
    appendAnnotation: vi.fn(async () => { throw new RequestError('unavailable'); }),
    compareRecordings: vi.fn(async () => { throw new RequestError('unavailable'); }),
    indexRecording: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _signal?: AbortSignal): Promise<void> => {}),
    searchRecording: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _options: SearchOptions, _signal?: AbortSignal): Promise<SearchResult> => searchResult),
    searchPassages: vi.fn(async (_session: Session, _workspaceId: string, _recordingId: string, _limit: number, _signal?: AbortSignal): Promise<PassageResult> => rankedPassage(candidate.id)),
    uploadRecording: vi.fn(async (_session: Session, _workspaceId: string, _file: File, _title: string, _authorized: boolean, _signal?: AbortSignal): Promise<Recording> => recording),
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
  vi.restoreAllMocks();
  localStorage.clear();
  sessionStorage.clear();
});

describe('workspace membership management', () => {
  const owner: WorkspaceMember = {user_id: 'c2719daf-bc2f-49cf-b40c-bd2d4fef7504', role: 'owner', active: true};
  const member: WorkspaceMember = {user_id: 'a2719daf-bc2f-49cf-b40c-bd2d4fef7504', role: 'viewer', active: true};
  const other = {id: 'e2719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Other workspace'};
  const load = 'Load workspace members';

  it('requires confirmation and rereads membership after the server accepts revocation', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockResolvedValue([{...workspace, role: 'owner'}]);
    client.listWorkspaceMembers.mockResolvedValueOnce([owner, member]).mockResolvedValueOnce([owner, {...member, active: false}]);
    let complete!: () => void;
    client.revokeWorkspaceMember.mockImplementationOnce(() => new Promise<void>(resolve => { complete = resolve; }));
    vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', {name: workspace.name}));
    expect(client.listWorkspaceMembers).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: load}));
    const revoke = await screen.findByRole('button', {name: `Revoke access for ${member.user_id}`});
    expect(screen.queryByRole('button', {name: `Revoke access for ${owner.user_id}`})).toBeNull();
    fireEvent.click(revoke);
    expect(client.revokeWorkspaceMember).not.toHaveBeenCalled();
    fireEvent.click(revoke);
    expect(client.revokeWorkspaceMember).toHaveBeenCalledWith(expect.anything(), workspace.id, member.user_id, expect.any(AbortSignal));
    expect(revoke).toHaveProperty('disabled', true);
    expect(screen.getByText(member.user_id)).toBeTruthy();
    expect(screen.queryByText('Workspace access revoked.')).toBeNull();
    await act(async () => complete());
    expect(screen.getByText('Workspace access revoked.')).toBeTruthy();
    expect(screen.getByText(/Inactive/)).toBeTruthy();
    expect(screen.queryByRole('button', {name: `Revoke access for ${member.user_id}`})).toBeNull();
    expect(client.listWorkspaceMembers).toHaveBeenCalledTimes(2);
  });

  it('hides the controls for known non-owners and handles uniform denial without ending the session', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockResolvedValue([workspace, {...other, role: 'viewer'}]);
    client.listWorkspaceMembers.mockRejectedValueOnce(new RequestError('forbidden'));
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', {name: other.name}));
    expect(screen.queryByRole('button', {name: load})).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: workspace.name}));
    fireEvent.click(screen.getByRole('button', {name: load}));
    expect(await screen.findByText('Workspace members or the requested action are unavailable.')).toBeTruthy();
    expect(screen.getByRole('button', {name: 'Sign out'})).toBeTruthy();
    expect(client.revokeWorkspaceMember).not.toHaveBeenCalled();
  });

  it.each(['forbidden', 'unauthorized'] as const)('clears member IDs after a %s revocation', async code => {
    const client = mockedClient();
    client.listWorkspaceMembers.mockResolvedValueOnce([owner, member]);
    client.revokeWorkspaceMember.mockRejectedValueOnce(new RequestError(code));
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', {name: workspace.name}));
    fireEvent.click(screen.getByRole('button', {name: load}));
    fireEvent.click(await screen.findByRole('button', {name: `Revoke access for ${member.user_id}`}));
    await screen.findByText(code === 'forbidden' ? 'Workspace members or the requested action are unavailable.' :
      'Your session ended. Sign in again to continue.');
    expect(screen.queryByText(owner.user_id)).toBeNull();
    expect(screen.queryByText(member.user_id)).toBeNull();
    expect(screen.queryByText('Workspace access revoked.')).toBeNull();
    expect(client.listWorkspaceMembers).toHaveBeenCalledTimes(1);
  });

  it('aborts pending results on a workspace switch and clears loaded rows on sign out', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockResolvedValue([workspace, other]);
    let complete!: (rows: WorkspaceMember[]) => void;
    client.listWorkspaceMembers.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
    client.listWorkspaceMembers.mockResolvedValueOnce([owner]);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', {name: workspace.name}));
    fireEvent.click(screen.getByRole('button', {name: load}));
    const signal = client.listWorkspaceMembers.mock.calls[0][2];
    fireEvent.click(screen.getByRole('button', {name: other.name}));
    expect(signal?.aborted).toBe(true);
    await act(async () => complete([member]));
    expect(screen.queryByText(member.user_id)).toBeNull();
    fireEvent.click(screen.getByRole('button', {name: load}));
    expect(await screen.findByText(owner.user_id)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: 'Sign out'}));
    await screen.findByRole('button', {name: 'Sign in'});
    expect(screen.queryByText(owner.user_id)).toBeNull();
  });
});

describe('local recording erasure requests', () => {
  const action = /Request deletion of Calibration/;
  const accepted = 'Erasure requested. Physical erasure is processed separately.';

  it('requires confirmation, keeps the row pending and reloads the authorized library after acceptance', async () => {
    const client = mockedClient();
    client.listWorkspaces.mockResolvedValueOnce([{ ...workspace, role: 'owner' }]);
    client.listRecordings.mockResolvedValueOnce([recording]).mockResolvedValueOnce([]);
    let resolve!: () => void;
    client.requestRecordingErasure.mockImplementationOnce(() => new Promise<void>(done => { resolve = done; }));
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    const erase = await screen.findByRole('button', { name: action }) as HTMLButtonElement;
    expect(screen.getByRole('heading', { name: 'Recording analysis' })).toBeTruthy();
    fireEvent.click(erase);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Calibration” (calibration.wav)'));
    expect(client.requestRecordingErasure).not.toHaveBeenCalled();
    fireEvent.click(erase);
    expect(client.requestRecordingErasure).toHaveBeenCalledWith(expect.anything(), workspace.id, recording.id, expect.any(AbortSignal));
    expect(erase.disabled).toBe(true);
    fireEvent.click(erase);
    expect(client.requestRecordingErasure).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('heading', { name: 'Recording analysis' })).toBeNull();
    expect(screen.getByText(recording.title)).toBeTruthy();
    expect(screen.queryByText(accepted)).toBeNull();
    await act(async () => resolve());
    expect(await screen.findByText(accepted)).toBeTruthy();
    expect(await screen.findByText('No recordings yet.')).toBeTruthy();
    expect(screen.queryByText(recording.title)).toBeNull();
    expect(client.listRecordings).toHaveBeenCalledTimes(2);
  });

  it.each(['viewer', 'remote API'] as const)('hides the deletion control for %s', async restriction => {
    const client = mockedClient();
    if (restriction === 'viewer') client.listWorkspaces.mockResolvedValueOnce([{ ...workspace, role: 'viewer' }]);
    else client.recordingErasureEnabled = false;
    client.listRecordings.mockResolvedValueOnce([recording]);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    await screen.findByText(recording.title);
    expect(screen.queryByRole('button', { name: action })).toBeNull();
  });

  it.each([
    ['forbidden', 'This recording or deletion action is unavailable.'],
    ['unavailable', 'The erasure request could not be confirmed. Check the refreshed library before trying again.'],
  ] as const)('refreshes after %s without claiming acceptance or retrying', async (code, expectedError) => {
    const client = mockedClient();
    client.listRecordings.mockResolvedValue([recording]);
    client.requestRecordingErasure.mockRejectedValueOnce(new RequestError(code));
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    fireEvent.click(await screen.findByRole('button', { name: action }));
    expect(await screen.findByText(expectedError)).toBeTruthy();
    expect(await screen.findByRole('button', { name: action })).toBeTruthy();
    expect(screen.queryByText(accepted)).toBeNull();
    expect(client.requestRecordingErasure).toHaveBeenCalledTimes(1);
    expect(client.listRecordings).toHaveBeenCalledTimes(2);
  });

  it.each(['workspace switch', 'sign-out'])('aborts on %s and discards a late response', async departure => {
    const client = mockedClient();
    const other = { id: '2d229f11-ff05-4444-95b5-9ff6453db123', name: 'Other workspace' };
    client.listWorkspaces.mockResolvedValue([workspace, other]);
    client.listRecordings.mockResolvedValueOnce([recording]);
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    let resolve!: () => void;
    client.requestRecordingErasure.mockImplementationOnce(() => new Promise<void>(done => { resolve = done; }));
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    fireEvent.click(await screen.findByRole('button', { name: action }));
    const signal = client.requestRecordingErasure.mock.calls[0][3]!;
    if (departure === 'workspace switch') {
      fireEvent.click(screen.getByRole('button', { name: other.name }));
      await screen.findByText('No recordings yet.');
    } else {
      fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
      await screen.findByRole('heading', { name: 'Sign in' });
      await signIn();
    }
    expect(signal.aborted).toBe(true);
    await act(async () => resolve());
    expect(screen.queryByText(accepted)).toBeNull();
    expect(screen.queryByText(recording.title)).toBeNull();
    expect(client.listRecordings).toHaveBeenCalledTimes(departure === 'workspace switch' ? 2 : 1);
  });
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


describe('private recording library', () => {
  it('lists only after selecting a workspace and refreshes from server after explicit rights upload', async () => {
    const client = mockedClient();
    client.listRecordings.mockResolvedValueOnce([]).mockResolvedValueOnce([recording]);
    render(<App client={client} />);
    await signIn();
    expect(client.listRecordings).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    await screen.findByText('No recordings yet.');
    const upload = screen.getByRole('button', { name: 'Upload recording' }) as HTMLButtonElement;
    expect(upload.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Recording title'), { target: { value: 'Calibration' } });
    const file = new File([new Uint8Array(4)], 'calibration.wav', { type: 'audio/wav' });
    fireEvent.change(screen.getByLabelText('WAV recording'), { target: { files: [file] } });
    fireEvent.click(screen.getByRole('checkbox'));
    expect(upload.disabled).toBe(false);
    fireEvent.submit(upload.closest('form')!);
    await screen.findByText('Calibration');
    expect(client.uploadRecording).toHaveBeenCalledWith(expect.anything(), workspace.id, file, 'Calibration', true, expect.any(AbortSignal));
    expect(client.listRecordings).toHaveBeenCalledTimes(2);
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(false);
  });

  it('aborts and discards a late recording list after switching workspaces', async () => {
    const client = mockedClient();
    const other = { id: '2d229f11-ff05-4444-95b5-9ff6453db123', name: 'Other workspace' };
    client.listWorkspaces.mockResolvedValueOnce([workspace, other]);
    let resolve!: (items: Recording[]) => void;
    client.listRecordings.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    await waitFor(() => expect(client.listRecordings).toHaveBeenCalledTimes(1));
    const signal = client.listRecordings.mock.calls[0][2]!;
    fireEvent.click(await screen.findByRole('button', { name: other.name }));
    await screen.findByText('No recordings yet.');
    expect(signal.aborted).toBe(true);
    resolve([recording]);
    expect(screen.queryByText(recording.title)).toBeNull();
  });

  it('aborts upload and clears private recording data immediately on logout', async () => {
    const client = mockedClient();
    client.listRecordings.mockResolvedValueOnce([recording]);
    let resolve!: (item: Recording) => void;
    client.uploadRecording.mockImplementationOnce(() => new Promise(r => { resolve = r; }));
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    await screen.findByText(recording.title);
    fireEvent.change(screen.getByLabelText('Recording title'), { target: { value: 'Calibration' } });
    fireEvent.change(screen.getByLabelText('WAV recording'), { target: { files: [new File(['x'], 'test.wav')] } });
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.submit(screen.getByRole('button', { name: 'Upload recording' }).closest('form')!);
    await waitFor(() => expect(client.uploadRecording).toHaveBeenCalledTimes(1));
    const signal = client.uploadRecording.mock.calls[0][5]!;
    fireEvent.click(screen.getByRole('button', { name: 'Sign out' }));
    await screen.findByRole('heading', { name: 'Sign in' });
    expect(signal.aborted).toBe(true);
    resolve(recording);
    expect(screen.queryByText(recording.title)).toBeNull();
    expect(screen.queryByLabelText('WAV recording')).toBeNull();
  });

  it('shows recording permission denial without ending otherwise valid workspace session', async () => {
    const client = mockedClient();
    client.listRecordings.mockRejectedValueOnce(new RequestError('forbidden'));
    render(<App client={client} />);
    await signIn();
    fireEvent.click(await screen.findByRole('button', { name: workspace.name }));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(screen.getByRole('heading', { name: 'Your workspaces' })).toBeTruthy();
    expect(screen.queryByText(recording.title)).toBeNull();
  });
});

const candidate: Recording = {...recording, id: '2d229f11-ff05-4444-95b5-9ff6453db123', title: 'Candidate', filename: 'candidate.wav'};
const searchResult: SearchResult = {
  status: 'ranked', component: 'acoustic', transposition_invariant: false, source_span_seconds: [0, .5],
  matches: [{recording_id: candidate.id, analysis_span_seconds: [0, .5], selected_distance: .25,
    evidence: {version:'acoustic-pitch-class-v1', acoustic_distance:.25, pitch_class_distance:null, candidate_rotation:null}}],
  limitations: ['whole_analyzed_recording_not_matched_passage', 'indexed_candidates_only',
    'acoustic_statistics_and_optional_unordered_pitch_classes', 'distances_not_calibrated_match_confidence'],
};
async function enterLibrary(client: ReturnType<typeof mockedClient>, records = [recording, candidate]) {
  client.listRecordings.mockResolvedValue(records);
  render(<App client={client} />);
  await signIn();
  fireEvent.click(await screen.findByRole('button', {name:workspace.name}));
  await screen.findByLabelText('Source recording');
  expect(client.searchRecording).not.toHaveBeenCalled();
  expect(client.indexRecording).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText('Source recording'), {target:{value:recording.id}});
}
describe('private whole-recording retrieval', () => {
  it('explicitly indexes or searches a selected private recording and displays measured evidence', async () => {
    const client = mockedClient();
    await enterLibrary(client);
    expect(screen.getByText(/Whole-recording search ranks candidates/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name:'Index selected recording'}));
    expect(await screen.findByText('Index updated for selected recording.')).toBeTruthy();
    expect(client.indexRecording).toHaveBeenCalledWith(expect.anything(),workspace.id,recording.id,expect.any(AbortSignal));
    expect(client.searchRecording).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name:'Search similar recordings'}));
    expect(await screen.findByText('Selected distance: 0.250')).toBeTruthy();
    expect(screen.getByText('Analysis span: 0.00–0.50 s')).toBeTruthy();
    expect(screen.getByText(/it is not match confidence/)).toBeTruthy();
    expect(client.searchRecording).toHaveBeenCalledWith(expect.anything(),workspace.id,recording.id,
      {component:'acoustic',limit:5,transposition_invariant:false},expect.any(AbortSignal));
  });
  it('rejects candidates outside the current private library without displaying identifiers', async () => {
    const client = mockedClient();
    const unknown = '9d229f11-ff05-4444-95b5-9ff6453db123';
    client.searchRecording.mockResolvedValueOnce({...searchResult,
      matches:[{...searchResult.matches[0],recording_id:unknown}]});
    await enterLibrary(client);
    fireEvent.click(screen.getByRole('button', {name:'Search similar recordings'}));
    expect(await screen.findByText(/Search results do not match the current library/)).toBeTruthy();
    expect(screen.queryByText(unknown)).toBeNull();
    expect(screen.queryByText('Selected distance: 0.250')).toBeNull();
  });
  it('aborts search on library refresh, resets source and discards late results', async () => {
    const client = mockedClient();
    let resolve!: (value: SearchResult) => void;
    client.searchRecording.mockImplementationOnce(() => new Promise(r => {resolve=r;}));
    await enterLibrary(client);
    fireEvent.click(screen.getByRole('button', {name:'Search similar recordings'}));
    await waitFor(() => expect(client.searchRecording).toHaveBeenCalled());
    const signal = client.searchRecording.mock.calls[0][4]!;
    fireEvent.click(screen.getByRole('button',{name:'Refresh recordings'}));
    await waitFor(() => expect(signal.aborted).toBe(true));
    await screen.findByLabelText('Source recording');
    resolve(searchResult);
    expect((screen.getByLabelText('Source recording') as HTMLSelectElement).value).toBe('');
    expect(screen.queryByText('Selected distance: 0.250')).toBeNull();
  });
  it('aborts pending search on logout and discards late results', async () => {
    const client = mockedClient();
    let resolve!: (value: SearchResult) => void;
    client.searchRecording.mockImplementationOnce(() => new Promise(r => {resolve=r;}));
    await enterLibrary(client);
    fireEvent.click(screen.getByRole('button', {name:'Search similar recordings'}));
    await waitFor(() => expect(client.searchRecording).toHaveBeenCalled());
    const signal = client.searchRecording.mock.calls[0][4]!;
    fireEvent.click(screen.getByRole('button',{name:'Sign out'}));
    await screen.findByRole('heading',{name:'Sign in'});
    expect(signal.aborted).toBe(true);
    resolve(searchResult);
    expect(screen.queryByText('Selected distance: 0.250')).toBeNull();
  });
});

describe('private passage search', () => {
  const result = rankedPassage(candidate.id);
  const action = () => screen.getByRole('button', {name: 'Search for passages'}) as HTMLButtonElement;

  it('requests passages explicitly through the browser client and displays backend rank and both timestamps', async () => {
    const client = mockedClient();
    const another = {...candidate, id: '8d229f11-ff05-4444-95b5-9ff6453db123', title: 'Other candidate',
      filename: 'other.wav', duration_seconds: 10};
    const first = result.matches[0];
    const body = {...result, matches: [
      first,
      {...first, recording_id: another.id, alignment: {...first.alignment, pitch_error_cents: 22}},
    ]};
    const send = vi.fn(async () => new Response(JSON.stringify(body), {status: 200}));
    const apiOrigin = 'http://localhost:8000';
    const api = makeClient({apiOrigin, supabaseOrigin: 'https://auth.example.test',
      publishableKey: 'sb_publishable_noncredential'}, send);
    client.searchPassages.mockImplementationOnce(api.searchPassages);
    // Put the second-ranked recording first in the library to detect client-side reordering.
    await enterLibrary(client, [{...recording, duration_seconds: 10}, another, {...candidate, duration_seconds: 10}]);
    expect(send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: 'Search similar recordings'}));
    await screen.findByText('Selected distance: 0.250');
    fireEvent.click(action());
    const results = await screen.findByRole('region', {name: 'Ranked passages'});
    const rows = within(results).getAllByRole('listitem');
    expect(rows.map(row => row.querySelector('strong')?.textContent)).toEqual([
      'Candidate — candidate.wav', 'Other candidate — other.wav',
    ]);
    expect(within(rows[0]).getByText('Source time range: 1.00–6.00 s')).toBeTruthy();
    expect(within(rows[0]).getByText('Candidate time range: 0.50–5.50 s')).toBeTruthy();
    expect(within(rows[0]).getByText('Matched pitch observations: 10')).toBeTruthy();
    expect(send).toHaveBeenCalledExactlyOnceWith(
      apiOrigin + '/api/workspaces/' + workspace.id + '/recordings/' + recording.id + '/passages?limit=5',
      expect.objectContaining({headers: expect.objectContaining({Authorization: 'Bearer test-access-token'})}),
    );
    expect(client.indexRecording).not.toHaveBeenCalled();
    expect(screen.queryByText('Selected distance: 0.250')).toBeNull();
    fireEvent.change(screen.getByLabelText('Source recording'), {target: {value: candidate.id}});
    expect(screen.queryByRole('region', {name: 'Ranked passages'})).toBeNull();
  });

  it.each([
    ['insufficient_query_evidence', 'The source has too little supported evidence for passage search.'],
    ['no_comparable_passages', 'No comparable passages were found among the indexed candidates checked.'],
  ] as const)('shows a distinct %s outcome without a match', async (status, notice) => {
    const client = mockedClient();
    client.searchPassages.mockResolvedValueOnce({...result, status, matches: []});
    await enterLibrary(client);
    fireEvent.click(action());
    expect(await screen.findByText(notice)).toBeTruthy();
    expect(screen.queryByRole('region', {name: 'Ranked passages'})).toBeNull();
    expect(client.searchRecording).not.toHaveBeenCalled();
  });

  it('withholds all returned results if a candidate is outside the current library', async () => {
    const client = mockedClient();
    const outside = '9d229f11-ff05-4444-95b5-9ff6453db123';
    const foreign = {...candidate, id: outside, workspace_id: '7d229f11-ff05-4444-95b5-9ff6453db123',
      title: 'Outside candidate'};
    client.searchPassages.mockResolvedValueOnce({...result, matches: [
      result.matches[0], {...result.matches[0], recording_id: outside},
    ]});
    await enterLibrary(client, [recording, candidate, foreign]);
    fireEvent.click(action());
    expect(await screen.findByText(/Search results do not match the current library/)).toBeTruthy();
    expect(screen.queryByText(outside)).toBeNull();
    expect(screen.queryByText('Outside candidate', {selector: 'strong'})).toBeNull();
    expect(screen.queryByRole('region', {name: 'Ranked passages'})).toBeNull();
  });

  it.each(['Refresh recordings', 'Another workspace', 'Sign out'])('aborts and discards a late response after %s', async departure => {
    const client = mockedClient();
    const another = {...workspace, id: '8d229f11-ff05-4444-95b5-9ff6453db123', name: 'Another workspace'};
    client.listWorkspaces.mockResolvedValue([workspace, another]);
    let finish!: (value: PassageResult) => void;
    client.searchPassages.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await enterLibrary(client);
    fireEvent.click(action());
    expect(action().disabled).toBe(true);
    fireEvent.click(action());
    expect(client.searchPassages).toHaveBeenCalledTimes(1);
    const signal = client.searchPassages.mock.calls[0][4]!;
    fireEvent.click(screen.getByRole('button', {name: departure}));
    await waitFor(() => expect(signal.aborted).toBe(true));
    await act(async () => finish(result));
    expect(screen.queryByRole('region', {name: 'Ranked passages'})).toBeNull();
  });

  it('clears the session on an unauthorized response', async () => {
    const client = mockedClient();
    client.searchPassages.mockRejectedValueOnce(new RequestError('unauthorized'));
    await enterLibrary(client);
    fireEvent.click(action());
    expect(await screen.findByRole('heading', {name: 'Sign in'})).toBeTruthy();
    expect(screen.queryByRole('button', {name: 'Search for passages'})).toBeNull();
  });
});

describe('analysis panel integration', () => {
  it('only queues on explicit action and clears status on refresh', async () => {
    const client = mockedClient();
    await enterLibrary(client);
    expect(client.enqueueAnalysis).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText('Recording to analyze'), {target:{value:recording.id}});
    fireEvent.click(screen.getByRole('button', {name:'Request analysis'}));
    expect(await screen.findByText('Analysis status: Queued')).toBeTruthy();
    expect(client.enqueueAnalysis).toHaveBeenCalledWith(expect.anything(),workspace.id,recording.id,expect.any(AbortSignal));
    expect(client.getAnalysisStatus).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name:'Refresh recordings'}));
    await screen.findByLabelText('Recording to analyze');
    expect(screen.queryByText('Analysis status: Queued')).toBeNull();
  });
});

describe('manual graph and numerical comparison integration', () => {
  it('shows opt-in panels without automatic data requests and clears graph selection on library refresh', async () => {
    const client = mockedClient();
    await enterLibrary(client);
    expect(screen.getByRole('heading', {name:'Manual version history'})).toBeTruthy();
    expect(screen.getByRole('heading', {name:'Compare two recordings'})).toBeTruthy();
    expect(client.listProjects).not.toHaveBeenCalled();
    expect(client.compareRecordings).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name:'Load projects'}));
    await screen.findByLabelText('Graph project');
    expect(client.listProjects).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', {name:'Refresh recordings'}));
    await screen.findByRole('button', {name:'Load projects'});
    expect(screen.queryByLabelText('Graph project')).toBeNull();
    expect(client.listProjects).toHaveBeenCalledTimes(1);
  });
});
