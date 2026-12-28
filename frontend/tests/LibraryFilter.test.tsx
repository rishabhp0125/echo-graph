// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import LibraryFilter from '../src/LibraryFilter';
import type { Recording } from '../src/api';

const workspaceId = 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504';
const otherWorkspaceId = '2d229f11-ff05-4444-95b5-9ff6453db123';
const mono: Recording = {
  id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspaceId,
  filename: 'calibration-a.wav', title: 'Calibration α', content_type: 'audio/wav',
  size_bytes: 4, duration_seconds: 0.5, sample_rate: 8000, channels: 1,
  codec: 'pcm_s16le', format: 'wav', created_at: '2026-12-26T00:00:00Z',
};
const stereo: Recording = {
  ...mono, id: '1d229f11-ff05-4444-95b5-9ff6453db123',
  filename: 'calibration-b.wav', title: 'Test Café', channels: 2,
};
const foreign: Recording = {
  ...mono, id: '9d229f11-ff05-4444-95b5-9ff6453db123',
  workspace_id: otherWorkspaceId, title: 'Foreign metadata', filename: 'not-permitted.wav',
};
const records = [mono, stereo, foreign];

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
});

function changeQuery(value: string) {
  fireEvent.change(screen.getByLabelText('Search recording metadata'), { target: { value } });
}
function changeChannels(value: string) {
  fireEvent.change(screen.getByLabelText('Audio channels'), { target: { value } });
}

describe('current-library metadata filter', () => {
  it('shows only active workspace records and counts; case-insensitive terms match title or filename together', () => {
    render(<LibraryFilter workspaceId={workspaceId} records={records} />);
    expect(screen.getByText('2 of 2 loaded recordings')).toBeTruthy();
    expect(screen.getByText(mono.title)).toBeTruthy();
    expect(screen.getByText(stereo.title)).toBeTruthy();
    expect(screen.queryByText(foreign.title)).toBeNull();
    changeQuery('  TEST   CALIBRATION-B.WAV ');
    expect(screen.getByText('1 of 2 loaded recordings')).toBeTruthy();
    expect(screen.queryByText(mono.title)).toBeNull();
    expect(screen.getByText(stereo.title)).toBeTruthy();
    changeQuery('foreign');
    expect(screen.getByText('0 of 2 loaded recordings')).toBeTruthy();
    expect(screen.queryByText(foreign.filename)).toBeNull();
  });

  it('combines normalized Unicode text and channels without changing the source list', () => {
    render(<LibraryFilter workspaceId={workspaceId} records={records} />);
    changeQuery('CAFE\u0301');
    expect(screen.getByText(stereo.title)).toBeTruthy();
    changeChannels('1');
    expect(screen.getByText('No recordings match these filters.')).toBeTruthy();
    changeChannels('2');
    expect(screen.getByText(stereo.title)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(screen.getByText('2 of 2 loaded recordings')).toBeTruthy();
    expect((screen.getByLabelText('Search recording metadata') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Audio channels') as HTMLSelectElement).value).toBe('all');
    expect(records).toEqual([mono, stereo, foreign]);
  });

  it('discards removed records immediately and resets filter values on scope changes', () => {
    const { rerender } = render(<LibraryFilter workspaceId={workspaceId} records={records} />);
    changeQuery('café');
    changeChannels('2');
    rerender(<LibraryFilter workspaceId={workspaceId} records={[mono]} />);
    expect(screen.queryByText(stereo.title)).toBeNull();
    expect(screen.getByText('0 of 1 loaded recordings')).toBeTruthy();
    rerender(<LibraryFilter workspaceId={otherWorkspaceId} records={[foreign, mono]} />);
    expect((screen.getByLabelText('Search recording metadata') as HTMLInputElement).value).toBe('');
    expect((screen.getByLabelText('Audio channels') as HTMLSelectElement).value).toBe('all');
    expect(screen.getByText(foreign.title)).toBeTruthy();
    expect(screen.queryByText(mono.title)).toBeNull();
  });

  it('bounds the search input and never persists queries, channel selections, or results', () => {
    const { unmount } = render(<LibraryFilter workspaceId={workspaceId} records={records} />);
    changeQuery('x'.repeat(1000));
    expect((screen.getByLabelText('Search recording metadata') as HTMLInputElement).value.length).toBe(160);
    changeChannels('2');
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
    unmount();
    expect(screen.queryByLabelText('Search recording metadata')).toBeNull();
    expect(screen.queryByText(stereo.title)).toBeNull();
  });
});
