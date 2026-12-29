// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SearchPanel from '../src/SearchPanel';
import { RequestError } from '../src/api';
import type { Client, Recording, SearchMatch, SearchResult, Session } from '../src/api';

const workspaceId = 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504';
const foreignWorkspaceId = '2d229f11-ff05-4444-95b5-9ff6453db123';
const session: Session = {accessToken: 'synthetic-auth-token', expiresAt: Date.now() + 60000};
const source: Recording = {
  id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspaceId,
  title: 'Source', filename: 'source.wav', content_type: 'audio/wav', size_bytes: 44,
  duration_seconds: 1, sample_rate: 8000, channels: 1, codec: 'pcm_s16le', format: 'wav',
  created_at: '2026-12-28T00:00:00Z',
};
const first = {...source, id: '1d229f11-ff05-4444-95b5-9ff6453db123', title: 'Acoustic fixture', filename: 'first.wav'};
const second = {...source, id: '3d229f11-ff05-4444-95b5-9ff6453db123', title: 'Test Café', filename: 'second.wav'};
const fallback = {...source, id: '4d229f11-ff05-4444-95b5-9ff6453db123', title: 'Fallback fixture', filename: 'third.wav'};
const foreign = {...source, id: '5d229f11-ff05-4444-95b5-9ff6453db123', title: 'Foreign fixture', workspace_id: foreignWorkspaceId};
const library = [source, first, second, fallback, foreign];

function match(recording: Recording, acoustic: number, pitch: number | null): SearchMatch {
  return {recording_id: recording.id, analysis_span_seconds: [0, 1], selected_distance: acoustic,
    evidence: {version: 'acoustic-pitch-class-v1', acoustic_distance: acoustic,
      pitch_class_distance: pitch, candidate_rotation: pitch === null ? null : 0}};
}

function acousticResult(matches: SearchMatch[]): SearchResult {
  return {status: 'ranked', component: 'acoustic', transposition_invariant: false,
    source_span_seconds: [0, 1], matches,
    limitations: ['whole_analyzed_recording_not_matched_passage', 'indexed_candidates_only',
      'acoustic_statistics_and_optional_unordered_pitch_classes', 'distances_not_calibrated_match_confidence']};
}

const mixed = acousticResult([match(fallback, .05, null), match(first, .1, .9), match(second, .4, .2)]);

function mount() {
  const client = {
    indexRecording: vi.fn<Client['indexRecording']>(),
    searchRecording: vi.fn<Client['searchRecording']>().mockResolvedValue(mixed),
    searchPassages: vi.fn<Client['searchPassages']>(),
  };
  const onExpired = vi.fn();
  const props = {client, onExpired, session, records: library, workspaceId};
  const view = render(<SearchPanel {...props} />);
  fireEvent.change(screen.getByLabelText('Source recording'), {target: {value: source.id}});
  return {client, onExpired, props, ...view};
}

function enableWeighted() {
  fireEvent.change(screen.getByLabelText('Compare by'), {target: {value: 'weighted'}});
}

function search() {
  fireEvent.click(screen.getByRole('button', {name: 'Search similar recordings'}));
}

function weight(value: string) {
  fireEvent.change(screen.getByLabelText('Acoustic weight'), {target: {value}});
}

function weightedRows() {
  return within(screen.getByRole('region', {name: 'Weighted results'})).getAllByRole('listitem');
}

afterEach(cleanup);

describe('weighted whole-recording retrieval', () => {
  it('requests up to 10 acoustic candidates after explicit opt-in and recomputes weighted order locally', async () => {
    const {client} = mount();
    expect(screen.queryByLabelText('Acoustic weight')).toBeNull();
    enableWeighted();
    expect(client.searchRecording).not.toHaveBeenCalled();
    search();
    const separate = await screen.findByRole('region', {name: 'Acoustic-only fallback'});
    expect(within(separate).getByText('Acoustic distance: 0.050')).toBeTruthy();
    expect(within(separate).queryByText(/Weighted distance/)).toBeNull();
    expect(weightedRows()[0].textContent).toContain('Test Café');
    expect(within(weightedRows()[0]).getByText('Weighted distance: 0.300')).toBeTruthy();
    expect(within(weightedRows()[1]).getByText('Weighted distance: 0.500')).toBeTruthy();
    expect(client.searchRecording).toHaveBeenCalledWith(session, workspaceId, source.id,
      {component: 'acoustic', limit: 10, transposition_invariant: false}, expect.any(AbortSignal));

    weight('90');
    expect(weightedRows()[0].textContent).toContain('Acoustic fixture');
    expect(within(weightedRows()[0]).getByText('Weighted distance: 0.180')).toBeTruthy();
    expect(client.searchRecording).toHaveBeenCalledTimes(1);
  });

  it('keeps acoustic tie order and includes candidates beyond the original five-result limit', async () => {
    const {client, props, rerender} = mount();
    const extra = Array.from({length: 8}, (_, index) => ({...first,
      id: `6d229f11-ff05-4444-95b5-9ff6453db12${index}`, title: `Candidate ${index + 1}`}));
    rerender(<SearchPanel {...props} records={[...library, ...extra]} />);
    client.searchRecording.mockResolvedValueOnce(acousticResult([
      match(first, .1, .9), match(second, .2, .8),
      ...extra.map((recording, index) => match(recording, .25 + index * .01, index === 7 ? 0 : .9)),
    ]));
    enableWeighted();
    search();
    await screen.findByRole('region', {name: 'Weighted results'});
    const rows = weightedRows();
    expect(rows).toHaveLength(10);
    expect(rows[0].textContent).toContain('Candidate 8');
    expect(rows[1].textContent).toContain('Acoustic fixture');
    expect(rows[2].textContent).toContain('Test Café');
  });

  it('shows only the acoustic fallback for absent pitch comparisons and filters returned metadata locally', async () => {
    const {client} = mount();
    client.searchRecording.mockResolvedValueOnce(acousticResult([match(first, .1, null), match(second, .4, null)]));
    enableWeighted();
    search();
    const separate = await screen.findByRole('region', {name: 'Acoustic-only fallback'});
    expect(screen.queryByRole('region', {name: 'Weighted results'})).toBeNull();
    expect(within(separate).getAllByRole('listitem')).toHaveLength(2);
    const filter = screen.getByLabelText('Filter returned candidates by title or filename') as HTMLInputElement;
    fireEvent.change(filter, {target: {value: 'CAFE\u0301 SECOND.WAV'}});
    expect(within(separate).getAllByRole('listitem')).toHaveLength(1);
    expect(within(separate).getByText('Test Café — second.wav')).toBeTruthy();
    fireEvent.change(filter, {target: {value: 'x'.repeat(200)}});
    expect(filter.value.length).toBe(160);
    expect(screen.getByText('No returned candidates match the title or filename filter.')).toBeTruthy();
    expect(client.searchRecording).toHaveBeenCalledTimes(1);
  });

  it('rejects an outside-library candidate before applying a title filter', async () => {
    const {client} = mount();
    client.searchRecording.mockResolvedValueOnce(acousticResult([match(first, .1, .2), match(foreign, .2, .1)]));
    enableWeighted();
    fireEvent.change(screen.getByLabelText('Filter returned candidates by title or filename'), {target: {value: first.title}});
    search();
    expect(await screen.findByRole('alert')).toHaveProperty('textContent',
      'Search results do not match the current library. Refresh recordings and try again.');
    expect(screen.queryByRole('region', {name: 'Weighted results'})).toBeNull();
    expect(screen.queryByText(foreign.id)).toBeNull();
  });

  it('aborts pending weighted results and resets choices on workspace change', async () => {
    const {client, props, rerender} = mount();
    let complete!: (result: SearchResult) => void;
    client.searchRecording.mockImplementationOnce(() => new Promise(resolve => {complete = resolve;}));
    enableWeighted();
    search();
    const signal = client.searchRecording.mock.calls[0][4];
    rerender(<SearchPanel {...props} workspaceId={foreignWorkspaceId} />);
    expect(signal?.aborted).toBe(true);
    await act(async () => {complete(mixed);});
    expect(screen.getByLabelText('Compare by')).toHaveProperty('value', 'acoustic');
    expect(screen.queryByRole('region', {name: 'Weighted results'})).toBeNull();
    expect(screen.queryByRole('region', {name: 'Acoustic-only fallback'})).toBeNull();
  });

  it('expires the session on an unauthorized weighted request', async () => {
    const {client, onExpired} = mount();
    client.searchRecording.mockRejectedValueOnce(new RequestError('unauthorized'));
    enableWeighted();
    search();
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('region', {name: 'Weighted results'})).toBeNull();
  });
});
