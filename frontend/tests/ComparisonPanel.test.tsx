// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ComparisonPanel from '../src/ComparisonPanel';
import { parseComparisonResult, type ComparisonResult } from '../src/comparisonContract';
import { RequestError } from '../src/api';
import type { Recording, Session } from '../src/api';

const workspaceId = 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504';
const session: Session = {accessToken:'test-access-token', expiresAt: Date.now() + 60_000};
const source: Recording = {id:'24bbc127-9798-43fd-8469-90aa513ecaed',workspace_id:workspaceId,
  filename:'calibration.wav',title:'First recording',content_type:'audio/wav',size_bytes:4,
  duration_seconds:10,sample_rate:8000,channels:1,codec:'pcm_s16le',format:'wav',
  created_at:'2026-12-26T00:00:00Z'};
const candidate: Recording = {...source,id:'6719daf0-bc2f-49cf-b40c-bd2d4fef7504',title:'Second recording'};
const outside: Recording = {...source,id:'f719daf0-bc2f-49cf-b40c-bd2d4fef7504',
  workspace_id:'2d229f11-ff05-4444-95b5-9ff6453db123',title:'Outside scope'};
const span = (start_seconds:number,end_seconds:number) => ({start_seconds,end_seconds});
const result: ComparisonResult = {
  version:'sparse-pitch-local-v1',status:'aligned',reason:null,source_span:span(1,8),
  candidate_span:span(0,7),matched_observations:10,source_coverage:0.9,candidate_coverage:0.8,
  pitch_error_cents:23.25,unmatched_source_before:span(0,1),unmatched_source_after:span(8,10),
  unmatched_candidate_before:null,unmatched_candidate_after:span(7,10),limitations:[
    'sparse_monophonic_observations','absolute_pitch_only','unobserved_audio_not_compared',
    'heuristic_evidence_not_calibrated_confidence','outside_aligned_span_not_proven_structural_change',
  ],
};
const abstained: ComparisonResult = {...result,status:'abstained',reason:'ambiguous_repeated_correspondence',
  matched_observations:0,source_span:null,candidate_span:null,source_coverage:null,candidate_coverage:null,
  pitch_error_cents:null,unmatched_source_before:null,unmatched_source_after:null,
  unmatched_candidate_before:null,unmatched_candidate_after:null};
function mockedClient() {
  return {compareRecordings:vi.fn(async (_s:Session,_w:string,_a:string,_b:string,
    _signal?:AbortSignal): Promise<ComparisonResult> => result)};
}
function mount(client = mockedClient()) {
  const onExpired = vi.fn();
  return {client,onExpired,...render(<ComparisonPanel client={client} session={session}
    workspaceId={workspaceId} records={[source,candidate,outside]} onExpired={onExpired}/>)};
}
function button() { return screen.getByRole('button',{name:'Compare selected recordings'}) as HTMLButtonElement; }
function select() {
  fireEvent.change(screen.getByLabelText('Comparison source'),{target:{value:source.id}});
  fireEvent.change(screen.getByLabelText('Comparison candidate'),{target:{value:candidate.id}});
}
afterEach(cleanup);

describe('comparison response boundary', () => {
  it('accepts a consistent measured response and explicit abstention', () => {
    expect(parseComparisonResult(result)).toEqual(result);
    expect(parseComparisonResult(abstained)).toEqual(abstained);
  });
  it('rejects extra fields, malformed spans, unbounded numbers and inconsistent evidence', () => {
    for (const malformed of [
      {...result,raw_observations:[1]}, {...result,version:'unknown'},
      {...result,pitch_error_cents:NaN}, {...result,source_coverage:0.7}, {...result,matched_observations:601},
      {...result,matched_observations:7}, {...result,matched_observations:8.5},
      {...result,source_span:span(8,1)}, {...result,candidate_span:span(0,301)},
      {...result,source_span:{...result.source_span,internal_id:'discard'}}, {...result,unmatched_source_before:null},
      {...result,unmatched_source_after:span(7,10)}, {...result,limitations:['other']},
      {...result,reason:'ambiguous_repeated_correspondence'}, {...abstained,matched_observations:8},
      {...abstained,source_coverage:0.9}, {...abstained,reason:null}, {...abstained,reason:'invented'},
    ]) expect(() => parseComparisonResult(malformed)).toThrow('Comparison response unavailable.');
  });
});

describe('private comparison panel', () => {
  it('requests only a manually selected distinct scoped pair and shows measured evidence and limitations', async () => {
    const {client} = mount();
    expect(button().disabled).toBe(true);
    expect(screen.queryByRole('option',{name:/Outside scope/})).toBeNull();
    select();
    expect(client.compareRecordings).not.toHaveBeenCalled();
    fireEvent.click(button());
    expect(await screen.findByText('Supported numerical correspondence found.')).toBeTruthy();
    expect(client.compareRecordings).toHaveBeenCalledWith(session,workspaceId,source.id,candidate.id,expect.any(AbortSignal));
    expect(screen.getByText('Mean absolute pitch error: 23.25 cents')).toBeTruthy();
    expect(screen.getByText('Aligned span: 1.00–8.00 s')).toBeTruthy();
    expect(screen.getByText('Outside span after: 7.00–10.00 s')).toBeTruthy();
    expect(screen.getByText(/not calibrated match confidence/)).toBeTruthy();
    expect(screen.queryByText(session.accessToken)).toBeNull();
    // Choosing the candidate as source clears the candidate rather than permitting self comparison.
    fireEvent.change(screen.getByLabelText('Comparison source'),{target:{value:candidate.id}});
    expect(button().disabled).toBe(true);
    expect(screen.queryByText('Supported numerical correspondence found.')).toBeNull();
  });
  it('shows abstention without false match or unrelatedness claim', async () => {
    const client = mockedClient(); client.compareRecordings.mockResolvedValueOnce(abstained);
    mount(client); select(); fireEvent.click(button());
    expect(await screen.findByText('No supported alignment.')).toBeTruthy();
    expect(screen.getByText('Ambiguous repeated correspondence.')).toBeTruthy();
    expect(screen.getByText('This does not establish that the recordings are unrelated.')).toBeTruthy();
    expect(screen.queryByText(/Mean absolute pitch error/)).toBeNull();
  });
  it('prevents concurrent requests and aborts and discards on removal', async () => {
    const client = mockedClient();
    let finish!: (r:ComparisonResult)=>void;
    client.compareRecordings.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    const {rerender,onExpired} = mount(client);
    select(); fireEvent.click(button());
    await waitFor(()=>expect(client.compareRecordings).toHaveBeenCalledTimes(1));
    expect(button().disabled).toBe(true); fireEvent.click(button());
    expect(client.compareRecordings).toHaveBeenCalledTimes(1);
    const signal = client.compareRecordings.mock.calls[0][4]!;
    rerender(<ComparisonPanel client={client} session={session} workspaceId={workspaceId}
      records={[source]} onExpired={onExpired}/>);
    expect(signal.aborted).toBe(true);
    await act(async()=>{finish(result);});
    expect(screen.queryByText('Supported numerical correspondence found.')).toBeNull();
    expect(button().disabled).toBe(true);
  });
  it('clears displayed evidence on session change and aborts outstanding work on unmount', async () => {
    const client = mockedClient();
    const {rerender,onExpired,unmount} = mount(client);
    select(); fireEvent.click(button());
    expect(await screen.findByText('Supported numerical correspondence found.')).toBeTruthy();
    rerender(<ComparisonPanel client={client} session={{...session,accessToken:'new-test-session'}}
      workspaceId={workspaceId} records={[source,candidate]} onExpired={onExpired}/>);
    expect(screen.queryByText('Supported numerical correspondence found.')).toBeNull();
    let finish!: (r:ComparisonResult)=>void;
    client.compareRecordings.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    fireEvent.click(button());
    await waitFor(()=>expect(client.compareRecordings).toHaveBeenCalledTimes(2));
    const signal = client.compareRecordings.mock.calls[1][4]!;
    unmount();
    expect(signal.aborted).toBe(true);
    await act(async()=>{finish(result);});
  });
  it('clears malformed result, hides private errors, and expires unauthorized session', async () => {
    const client = mockedClient();
    client.compareRecordings.mockResolvedValueOnce({...result,reason:'ambiguous_repeated_correspondence'});
    const {onExpired} = mount(client);
    select(); fireEvent.click(button());
    expect(await screen.findByText('Comparison is unavailable. Try again later.')).toBeTruthy();
    expect(screen.queryByText(/Mean absolute pitch error/)).toBeNull();
    client.compareRecordings.mockRejectedValueOnce(new Error('private diagnostic'));
    fireEvent.click(button());
    expect(await screen.findByText('Comparison is unavailable. Try again later.')).toBeTruthy();
    expect(screen.queryByText('private diagnostic')).toBeNull();
    client.compareRecordings.mockRejectedValueOnce(new RequestError('forbidden'));
    fireEvent.click(button());
    expect(await screen.findByText('Comparison is unavailable for these recordings.')).toBeTruthy();
    client.compareRecordings.mockRejectedValueOnce(new RequestError('unauthorized'));
    fireEvent.click(button());
    await waitFor(()=>expect(onExpired).toHaveBeenCalledTimes(1));
  });
});
