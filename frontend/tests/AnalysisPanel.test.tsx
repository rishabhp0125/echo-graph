// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import AnalysisPanel from '../src/AnalysisPanel';
import { RequestError } from '../src/api';
import type { AnalysisJob, Client, Recording, Session } from '../src/api';

const workspaceId = 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504';
const otherWorkspaceId = '2d229f11-ff05-4444-95b5-9ff6453db123';
const session: Session = { accessToken: 'test-access-token', expiresAt: Date.now() + 60_000 };
const recording: Recording = {
  id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspaceId,
  filename: 'calibration.wav', title: 'Calibration', content_type: 'audio/wav',
  size_bytes: 4, duration_seconds: 0.5, sample_rate: 8000, channels: 1,
  codec: 'pcm_s16le', format: 'wav', created_at: '2026-12-26T00:00:00Z',
};
const second: Recording = {
  ...recording, id: '6719daf0-bc2f-49cf-b40c-bd2d4fef7504', title: 'Another recording',
};
const outside: Recording = {
  ...recording, id: 'f719daf0-bc2f-49cf-b40c-bd2d4fef7504', workspace_id: otherWorkspaceId, title: 'Outside scope',
};
const job: AnalysisJob = {
  id: 'ac2719da-bc2f-49cf-b40c-bd2d4fef7504', workspace_id: workspaceId,
  recording_id: recording.id, status: 'queued', attempts: 0, failure_code: null,
  created_at: '2026-12-26T00:00:00Z', updated_at: '2026-12-26T00:00:00Z',
};

function mockedClient() {
  return {
    enqueueAnalysis: vi.fn(async (_session: Session, _workspace: string, _recording: string, _signal?: AbortSignal): Promise<AnalysisJob> => job),
    getAnalysisStatus: vi.fn(async (_session: Session, _workspace: string, _recording: string, _signal?: AbortSignal): Promise<AnalysisJob> => ({ ...job, status: 'succeeded', attempts: 1 })),
  } satisfies Pick<Client, 'enqueueAnalysis' | 'getAnalysisStatus'>;
}
function select(id = recording.id) {
  fireEvent.change(screen.getByLabelText('Recording to analyze'), { target: { value: id } });
}
function button(name: string) {
  return screen.getByRole('button', { name }) as HTMLButtonElement;
}
function mount(client = mockedClient(), records = [recording, second, outside]) {
  const onExpired = vi.fn();
  return { client, onExpired, ...render(<AnalysisPanel client={client} session={session}
    workspaceId={workspaceId} records={records} onExpired={onExpired} />) };
}
afterEach(cleanup);

describe('private recording analysis controls', () => {
  it('only requests work explicitly and refreshes actual server status manually', async () => {
    const {client} = mount();
    expect(button('Request analysis').disabled).toBe(true);
    expect(button('Check analysis status').disabled).toBe(true);
    expect(screen.queryByRole('option', { name: /Outside scope/ })).toBeNull();
    select();
    expect(client.enqueueAnalysis).not.toHaveBeenCalled();
    expect(client.getAnalysisStatus).not.toHaveBeenCalled();
    fireEvent.click(button('Request analysis'));
    expect(await screen.findByText('Analysis status: Queued')).toBeTruthy();
    expect(client.enqueueAnalysis).toHaveBeenCalledWith(session, workspaceId, recording.id, expect.any(AbortSignal));
    expect(client.getAnalysisStatus).not.toHaveBeenCalled();
    fireEvent.click(button('Check analysis status'));
    expect(await screen.findByText('Analysis status: Succeeded')).toBeTruthy();
    expect(screen.queryByText('Analysis status: Queued')).toBeNull();
    expect(client.getAnalysisStatus).toHaveBeenCalledWith(session, workspaceId, recording.id, expect.any(AbortSignal));
    expect(screen.queryByText(session.accessToken)).toBeNull();
    expect(screen.queryByText(job.id)).toBeNull();
  });

  it('reports bounded failure evidence without restarting a terminal job', async () => {
    const client = mockedClient();
    client.getAnalysisStatus.mockResolvedValueOnce({ ...job, status: 'failed', attempts: 3, failure_code: 'lease_expired' });
    mount(client);
    select();
    fireEvent.click(button('Check analysis status'));
    expect(await screen.findByText('Analysis status: Failed')).toBeTruthy();
    expect(screen.getByText('Worker attempts: 3 of 3')).toBeTruthy();
    expect(screen.getByText('The worker did not finish within its permitted lease.')).toBeTruthy();
    expect(client.enqueueAnalysis).not.toHaveBeenCalled();
    expect(client.getAnalysisStatus).toHaveBeenCalledTimes(1);
    select(second.id);
    expect(screen.queryByText('Analysis status: Failed')).toBeNull();
  });

  it('denies duplicate requests while a job call is pending and aborts on unmount', async () => {
    const client = mockedClient();
    let finish!: (value: AnalysisJob) => void;
    client.enqueueAnalysis.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const {unmount} = mount(client);
    select();
    fireEvent.click(button('Request analysis'));
    await waitFor(() => expect(client.enqueueAnalysis).toHaveBeenCalledTimes(1));
    expect(button('Request analysis').disabled).toBe(true);
    expect(button('Check analysis status').disabled).toBe(true);
    fireEvent.click(button('Request analysis'));
    fireEvent.click(button('Check analysis status'));
    expect(client.enqueueAnalysis).toHaveBeenCalledTimes(1);
    expect(client.getAnalysisStatus).not.toHaveBeenCalled();
    const signal = client.enqueueAnalysis.mock.calls[0][3]!;
    unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => { finish(job); });
    expect(screen.queryByText('Analysis status: Queued')).toBeNull();
  });

  it('aborts and hides a stale request when the selected recording is removed', async () => {
    const client = mockedClient();
    let finish!: (value: AnalysisJob) => void;
    client.getAnalysisStatus.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const {rerender, onExpired} = mount(client);
    select();
    fireEvent.click(button('Check analysis status'));
    await waitFor(() => expect(client.getAnalysisStatus).toHaveBeenCalledTimes(1));
    const signal = client.getAnalysisStatus.mock.calls[0][3]!;
    rerender(<AnalysisPanel client={client} session={session} workspaceId={workspaceId} records={[second]} onExpired={onExpired} />);
    expect(signal.aborted).toBe(true);
    await act(async () => { finish(job); });
    expect(screen.queryByText('Analysis status: Queued')).toBeNull();
    expect(button('Request analysis').disabled).toBe(true);
  });

  it('clears scope-mismatched results and uses generic denial', async () => {
    const client = mockedClient();
    client.getAnalysisStatus.mockResolvedValueOnce({ ...job, recording_id: outside.id });
    mount(client);
    select();
    fireEvent.click(button('Check analysis status'));
    expect(await screen.findByRole('alert')).toHaveProperty('textContent', 'Analysis status does not match the selected recording.');
    expect(screen.queryByText('Analysis status: Queued')).toBeNull();
    client.getAnalysisStatus.mockRejectedValueOnce(new RequestError('forbidden'));
    fireEvent.click(button('Check analysis status'));
    expect(await screen.findByText('Analysis or its status is unavailable for this recording.')).toBeTruthy();
    expect(screen.queryByText(outside.id)).toBeNull();
  });

  it('expires the session when identity is rejected without showing raw errors', async () => {
    const client = mockedClient();
    client.enqueueAnalysis.mockRejectedValueOnce(new Error('private diagnostic'));
    const {onExpired} = mount(client);
    select();
    fireEvent.click(button('Request analysis'));
    expect(await screen.findByText('Analysis is unavailable. Try again later.')).toBeTruthy();
    expect(screen.queryByText('private diagnostic')).toBeNull();
    client.getAnalysisStatus.mockRejectedValueOnce(new RequestError('unauthorized'));
    fireEvent.click(button('Check analysis status'));
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1));
  });
});
