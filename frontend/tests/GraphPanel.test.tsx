// @vitest-environment jsdom
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, describe, expect, it, vi} from 'vitest';
import GraphPanel from '../src/GraphPanel';
import {RequestError} from '../src/api';
import type {Recording, Session} from '../src/api';

const workspaceId = 'd2719daf-bc2f-49cf-b40c-bd2d4fef7504';
const outsideWorkspace = '2d229f11-ff05-4444-95b5-9ff6453db123';
const session: Session = {accessToken: 'synthetic-auth-token', expiresAt: Date.now() + 60000};
const record: Recording = {id: '24bbc127-9798-43fd-8469-90aa513ecaed', workspace_id: workspaceId,
  title: 'Recording A', filename: 'a.wav', content_type: 'audio/wav', size_bytes: 44,
  duration_seconds: 1, sample_rate: 8000, channels: 1, codec: 'pcm_s16le', format: 'wav',
  created_at: '2026-12-28T00:00:00Z'};
const second = {...record, id: '6719daf0-bc2f-49cf-b40c-bd2d4fef7504', title: 'Recording B', filename: 'b.wav'};
const outside = {...record, id: 'f719daf0-bc2f-49cf-b40c-bd2d4fef7504', workspace_id: outsideWorkspace, title: 'Outside private scope'};
const project = {id: '6c719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Project one'};
const idea = {id: '7c719daf-bc2f-49cf-b40c-bd2d4fef7504', name: 'Idea one'};
const a = {version_id: '8c719daf-bc2f-49cf-b40c-bd2d4fef7504', recording_id: record.id};
const b = {version_id: '9c719daf-bc2f-49cf-b40c-bd2d4fef7504', recording_id: second.id};
type Snapshot = {versions: typeof a[]; links: {parent_id: string; child_id: string; state: 'manual'}[]};
const pair: Snapshot = {versions: [a,b], links: []};
function clientMock() {
  return {
    listProjects: vi.fn(async (_s: Session, _w: string, _signal?: AbortSignal) => [project]),
    createProject: vi.fn(async (_s: Session, _w: string, name: string, _signal?: AbortSignal) => ({...project, name})),
    listIdeas: vi.fn(async (_s: Session, _w: string, _p: string, _signal?: AbortSignal) => [idea]),
    createIdea: vi.fn(async (_s: Session, _w: string, _p: string, name: string, _signal?: AbortSignal) => ({...idea,name})),
    getVersionGraph: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _signal?: AbortSignal): Promise<Snapshot> => ({versions: [a],links: []})),
    addVersion: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _r: string, _signal?: AbortSignal) => b),
    linkVersions: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _parent: string, _child: string, _signal?: AbortSignal) => {}),
  };
}
function mount(client = clientMock(), records = [record,second,outside]) {
  const onExpired = vi.fn();
  return {client,onExpired,...render(<GraphPanel client={client} session={session} workspaceId={workspaceId} records={records} onExpired={onExpired}/>)};
}
const click = (name: string) => fireEvent.click(screen.getByRole('button',{name}));
const change = (label: string,value: string) => fireEvent.change(screen.getByLabelText(label),{target:{value}});
async function enterProject() {
  click('Load projects'); await screen.findByLabelText('Graph project');
  change('Graph project',project.id); await screen.findByLabelText('Graph idea');
}
async function enterIdea() {
  await enterProject(); change('Graph idea',idea.id);
  await screen.findByRole('heading',{name:'Version nodes'});
}
afterEach(cleanup);

describe('manual version history',()=>{
  it('loads only on explicit action, adds authorized recordings, and renders server-confirmed parent-child links',async()=>{
    const client = clientMock();
    client.getVersionGraph.mockResolvedValueOnce({versions:[a],links:[]})
      .mockResolvedValueOnce(pair).mockResolvedValueOnce({...pair, links:[{parent_id:a.version_id,child_id:b.version_id,state:'manual'}]});
    mount(client);
    expect(client.listProjects).not.toHaveBeenCalled();
    await enterIdea();
    expect(client.listProjects).toHaveBeenCalledWith(session,workspaceId,expect.any(AbortSignal));
    expect(client.listIdeas).toHaveBeenCalledWith(session,workspaceId,project.id,expect.any(AbortSignal));
    expect(client.getVersionGraph).toHaveBeenCalledWith(session,workspaceId,project.id,idea.id,expect.any(AbortSignal));
    expect(screen.queryByRole('option',{name:/Outside private scope/})).toBeNull();
    expect(client.addVersion).not.toHaveBeenCalled();
    change('Recording for version',second.id); click('Add recording as version');
    await waitFor(()=>expect(screen.getAllByText('Node 2: Recording B — b.wav').length).toBeGreaterThan(0));
    expect(client.addVersion).toHaveBeenCalledWith(session,workspaceId,project.id,idea.id,second.id,expect.any(AbortSignal));
    change('Parent version',a.version_id); change('Child version',a.version_id);
    expect((screen.getByRole('button',{name:'Create manual link'}) as HTMLButtonElement).disabled).toBe(true);
    change('Child version',b.version_id); click('Create manual link');
    expect(await screen.findByText('Node 1: Recording A — a.wav → Node 2: Recording B — b.wav')).toBeTruthy();
    expect(client.linkVersions).toHaveBeenCalledWith(session,workspaceId,project.id,idea.id,a.version_id,b.version_id,expect.any(AbortSignal));
    expect(screen.queryByText(a.version_id)).toBeNull();
  });
  it('creates project and idea only through explicit actions, then refreshes actual lists',async()=>{
    const {client} = mount();
    click('Load projects'); await screen.findByLabelText('Graph project');
    change('New project name','  Private project  '); click('Create project');
    await screen.findByLabelText('Graph project');
    expect(client.createProject).toHaveBeenCalledWith(session,workspaceId,'Private project',expect.any(AbortSignal));
    expect(client.listProjects).toHaveBeenCalledTimes(2);
    change('Graph project',project.id); await screen.findByLabelText('Graph idea');
    change('New idea name','  Private idea  '); click('Create idea');
    await screen.findByLabelText('Graph idea');
    expect(client.createIdea).toHaveBeenCalledWith(session,workspaceId,project.id,'Private idea',expect.any(AbortSignal));
    expect(client.listIdeas).toHaveBeenCalledTimes(2);
  });
  it('does not reveal unavailable recording nodes or graph links',async()=>{
    const client = clientMock();
    client.getVersionGraph.mockResolvedValueOnce({versions:[{...a,recording_id:outside.id}],links:[]});
    mount(client);
    await enterProject(); change('Graph idea',idea.id);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent','Graph includes recordings unavailable in the current library. Refresh recordings before continuing.');
    expect(screen.queryByRole('heading',{name:'Version nodes'})).toBeNull();
    expect(screen.queryByText(outside.id)).toBeNull();
    expect(screen.queryByRole('button',{name:'Create manual link'})).toBeNull();
  });
  it('clears private data on denied mutation, does not retry, and never prints raw diagnostics',async()=>{
    const client = clientMock();
    client.addVersion.mockRejectedValueOnce(new Error('private server diagnostic'));
    mount(client); await enterIdea();
    change('Recording for version',second.id); click('Add recording as version');
    expect(await screen.findByRole('alert')).toHaveProperty('textContent','Graph change could not be confirmed. Reload projects before trying again.');
    expect(screen.queryByLabelText('Graph project')).toBeNull();
    expect(screen.queryByText('private server diagnostic')).toBeNull();
    expect(client.addVersion).toHaveBeenCalledTimes(1);
  });
  it('aborts and discards late private results across workspace/identity changes',async()=>{
    const client = clientMock();
    let finish!: (value: typeof project[])=>void;
    client.listProjects.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    const {rerender,onExpired} = mount(client); click('Load projects');
    await waitFor(()=>expect(client.listProjects).toHaveBeenCalledTimes(1));
    const signal=client.listProjects.mock.calls[0][2]!;
    rerender(<GraphPanel client={client} session={{...session}} workspaceId={outsideWorkspace} records={[]} onExpired={onExpired}/>);
    expect(signal.aborted).toBe(true);
    await act(async()=>{finish([project]);});
    expect(screen.queryByLabelText('Graph project')).toBeNull();
    expect(screen.queryByText(project.name)).toBeNull();
  });
  it('expires session on unauthorized response',async()=>{
    const client=clientMock(); client.listProjects.mockRejectedValueOnce(new RequestError('unauthorized'));
    const {onExpired}=mount(client); click('Load projects');
    await waitFor(()=>expect(onExpired).toHaveBeenCalledTimes(1));
    expect(screen.queryByLabelText('Graph project')).toBeNull();
  });
});
