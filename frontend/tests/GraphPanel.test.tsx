// @vitest-environment jsdom
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, describe, expect, it, vi} from 'vitest';
import GraphPanel from '../src/GraphPanel';
import {RequestError} from '../src/api';
import type {Recording, Session, Workspace} from '../src/api';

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
const otherIdea = {id: outside.id, name: 'Idea two'};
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
    getPreferredTake: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _signal?: AbortSignal):
      Promise<{version_id: string | null}> => ({version_id: null})),
    setPreferredTake: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, version_id: string | null,
      _signal?: AbortSignal) => ({version_id})),
    addVersion: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _r: string, _signal?: AbortSignal) => b),
    linkVersions: vi.fn(async (_s: Session, _w: string, _p: string, _i: string, _parent: string, _child: string, _signal?: AbortSignal) => {}),
    listAnnotations: vi.fn(async () => []),
    appendAnnotation: vi.fn(async () => {throw new Error('Unexpected annotation write');}),
  };
}
function mount(client = clientMock(), records = [record,second,outside], workspaceRole?: Workspace['role']) {
  const onExpired = vi.fn();
  return {client,onExpired,...render(<GraphPanel client={client} session={session} workspaceId={workspaceId}
    workspaceRole={workspaceRole} records={records} onExpired={onExpired}/>)};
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
  it('shows a deterministic branching graph with exact manual arrows and a readable link list',async()=>{
    const third = {...record, id: 'recording-c', title: 'Recording C', filename: 'c.wav'};
    const fourth = {...record, id: 'recording-d', title: 'Recording D', filename: 'd.wav'};
    const lone = {...record, id: 'recording-e', title: 'Unlinked recording', filename: 'e.wav'};
    const c = {version_id: 'c', recording_id: third.id};
    const d = {version_id: 'd', recording_id: fourth.id};
    const e = {version_id: 'e', recording_id: lone.id};
    const manual = (parent_id: string, child_id: string) => ({parent_id, child_id, state: 'manual' as const});
    const versions = [d, c, b, a, e];
    const links = [manual(a.version_id, c.version_id), manual(a.version_id, b.version_id),
      manual(b.version_id, d.version_id), manual(c.version_id, d.version_id), manual(a.version_id, d.version_id)];
    const client = clientMock();
    client.getVersionGraph.mockResolvedValueOnce({versions, links})
      .mockResolvedValueOnce({versions: [...versions].reverse(), links: [...links].reverse()});
    mount(client, [record, second, third, fourth, lone]);
    await enterIdea();

    const diagram = screen.getByRole('region',{name:'Version graph'});
    expect(diagram.tabIndex).toBe(0);
    const canvas = diagram.firstElementChild!;
    expect(canvas.getAttribute('aria-hidden')).toBe('true');
    const cards = [...canvas.querySelectorAll<HTMLElement>('.version-graph-card')];
    const [root, unlinked, branchB, branchC, merge] = cards;
    expect(cards.map(card => card.querySelector('strong')?.textContent)).toEqual([
      'Recording A', 'Unlinked recording', 'Recording B', 'Recording C', 'Recording D',
    ]);
    expect(unlinked.style.left).toBe(root.style.left);
    expect(branchB.style.left).toBe(branchC.style.left);
    expect(branchB.style.top).not.toBe(branchC.style.top);
    expect(parseInt(branchB.style.left)).toBeGreaterThan(parseInt(root.style.left));
    expect(parseInt(merge.style.left)).toBeGreaterThan(parseInt(branchB.style.left));
    expect(canvas.querySelectorAll('.version-graph-arrow')).toHaveLength(links.length);
    expect(screen.getByText('Node 1: Recording A — a.wav → Node 3: Recording C — c.wav')).toBeTruthy();
    expect(screen.getByText('Node 3: Recording C — c.wav → Node 4: Recording D — d.wav')).toBeTruthy();
    expect(screen.queryByText(/→.*Unlinked recording|Unlinked recording.*→/)).toBeNull();
    expect(client.linkVersions).not.toHaveBeenCalled();

    const markup = canvas.innerHTML;
    click('Refresh version graph');
    expect(screen.queryByRole('region',{name:'Version graph'})).toBeNull();
    const refreshed = await screen.findByRole('region',{name:'Version graph'});
    expect(refreshed.firstElementChild?.innerHTML).toBe(markup);
  });

  it.each([
    {label: 'a cycle', links: [
      {parent_id:a.version_id,child_id:b.version_id,state:'manual'},
      {parent_id:b.version_id,child_id:a.version_id,state:'manual'},
    ]},
    {label: 'an unrecognized endpoint', links: [{parent_id:a.version_id,child_id:'private-missing-id',state:'manual'}]},
    {label: 'a suggested relationship', links: [{parent_id:a.version_id,child_id:b.version_id,state:'suggested'}]},
  ])('withholds the graph and edits for $label',async({links})=>{
    const client = clientMock();
    client.getVersionGraph.mockResolvedValueOnce({...pair, links} as Snapshot);
    mount(client);
    await enterProject(); change('Graph idea',idea.id);
    expect(await screen.findByRole('alert')).toHaveProperty('textContent','Graph structure is unavailable. Refresh the version graph to try again.');
    expect(screen.queryByRole('region',{name:'Version graph'})).toBeNull();
    expect(screen.queryByRole('button',{name:'Create manual link'})).toBeNull();
    expect(screen.queryByText('private-missing-id')).toBeNull();
  });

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

describe('preferred take', () => {
  const currentA = 'Current preferred take: Node 1: Recording A — a.wav';
  const currentB = 'Current preferred take: Node 2: Recording B — b.wav';

  it('loads, chooses and clears a take only through explicit actions and confirmed responses', async () => {
    const client = clientMock();
    client.getVersionGraph.mockResolvedValue(pair);
    client.getPreferredTake.mockResolvedValueOnce({version_id: a.version_id});
    let finish!: (value: {version_id: string}) => void;
    client.setPreferredTake.mockImplementationOnce(() => new Promise(resolve => {finish = resolve;}));
    mount(client);
    await enterIdea();
    expect(client.getPreferredTake).not.toHaveBeenCalled();
    click('Load preferred take');
    expect(await screen.findByText(currentA)).toBeTruthy();
    expect(client.getPreferredTake).toHaveBeenCalledWith(session, workspaceId, project.id, idea.id, expect.any(AbortSignal));
    expect(screen.queryByRole('option', {name: /Outside private scope/})).toBeNull();
    change('Version for preferred take', b.version_id);
    expect(client.setPreferredTake).not.toHaveBeenCalled();
    click('Set preferred take'); click('Set preferred take');
    expect(client.setPreferredTake).toHaveBeenCalledTimes(1);
    expect(client.setPreferredTake).toHaveBeenCalledWith(session, workspaceId, project.id, idea.id, b.version_id,
      expect.any(AbortSignal));
    expect(screen.getByText(currentA)).toBeTruthy();
    expect(screen.queryByText(currentB)).toBeNull();
    await act(async () => finish({version_id: b.version_id}));
    expect(screen.getByText(currentB)).toBeTruthy();
    click('Clear preferred take');
    expect(await screen.findByText('No preferred take selected.')).toBeTruthy();
    expect(client.setPreferredTake).toHaveBeenLastCalledWith(session, workspaceId, project.id, idea.id, null,
      expect.any(AbortSignal));
    expect(client.getVersionGraph).toHaveBeenCalledTimes(1);
    expect(client.addVersion).not.toHaveBeenCalled();
    expect(client.linkVersions).not.toHaveBeenCalled();
    expect(client.appendAnnotation).not.toHaveBeenCalled();
  });

  it.each(['viewer', 'contributor'] as const)('allows a %s to read the current take', async role => {
    const client = clientMock();
    client.getPreferredTake.mockResolvedValue({version_id: a.version_id});
    mount(client, [record], role);
    await enterIdea(); click('Load preferred take');
    expect(await screen.findByText(currentA)).toBeTruthy();
    expect(screen.queryByRole('button', {name: 'Set preferred take'})).toBeNull();
    expect(screen.queryByRole('button', {name: 'Clear preferred take'})).toBeNull();
    expect(client.setPreferredTake).not.toHaveBeenCalled();
  });

  it('withholds out-of-graph responses and requires a manual reload after a denied write', async () => {
    const client = clientMock();
    client.getPreferredTake.mockResolvedValueOnce({version_id: b.version_id})
      .mockResolvedValueOnce({version_id: a.version_id});
    client.setPreferredTake.mockRejectedValueOnce(new RequestError('forbidden'));
    mount(client, [record, second], 'editor');
    await enterIdea(); click('Load preferred take');
    expect(await screen.findByRole('alert')).toHaveProperty('textContent',
      'The preferred take is unavailable in this graph. Refresh the version graph before loading it again.');
    expect(screen.queryByText(b.version_id)).toBeNull();
    expect(screen.queryByRole('button', {name: 'Clear preferred take'})).toBeNull();
    click('Reload preferred take');
    expect(await screen.findByText(currentA)).toBeTruthy();
    click('Clear preferred take');
    expect(await screen.findByRole('alert')).toHaveProperty('textContent',
      'The preferred take or requested action is unavailable for this idea. Reload the preferred take to continue.');
    expect(screen.queryByText(currentA)).toBeNull();
    expect(screen.queryByRole('button', {name: 'Clear preferred take'})).toBeNull();
    expect(client.getPreferredTake).toHaveBeenCalledTimes(2);
    expect(client.setPreferredTake).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('heading', {name: 'Time-aligned notes and milestones'})).toBeTruthy();
  });

  it.each(['idea', 'library', 'workspace'] as const)('ignores an aborted write after changing the %s', async scope => {
    const client = clientMock();
    client.listIdeas.mockResolvedValue([idea, otherIdea]);
    let finish!: (value: {version_id: string}) => void;
    client.setPreferredTake.mockImplementationOnce(() => new Promise(resolve => {finish = resolve;}));
    const {rerender, onExpired} = mount(client);
    await enterIdea(); click('Load preferred take');
    await screen.findByText('No preferred take selected.');
    change('Version for preferred take', a.version_id); click('Set preferred take');
    const signal = client.setPreferredTake.mock.calls[0][5]!;
    if (scope === 'idea') change('Graph idea', otherIdea.id);
    else rerender(<GraphPanel client={client} session={session} workspaceId={scope === 'workspace' ? outsideWorkspace : workspaceId}
      records={[record, second]} onExpired={onExpired} />);
    expect(signal.aborted).toBe(true);
    await act(async () => finish({version_id: a.version_id}));
    expect(screen.queryByText(currentA)).toBeNull();
    expect(screen.queryByRole('button', {name: 'Set preferred take'})).toBeNull();
    expect(client.getPreferredTake).toHaveBeenCalledTimes(1);
  });
});
