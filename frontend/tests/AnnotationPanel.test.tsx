// @vitest-environment jsdom
import {act, cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, describe, expect, it, vi} from 'vitest';
import GraphPanel from '../src/GraphPanel';
import {makeClient, type AnnotationDraft, type Recording, type Session, type VersionAnnotation} from '../src/api';

const workspaceId = '00000000-0000-4000-8000-000000000001';
const project = {id: '00000000-0000-4000-8000-000000000002', name: 'Project'};
const idea = {id: '00000000-0000-4000-8000-000000000003', name: 'Idea'};
const session: Session = {accessToken: 'synthetic-access-token', expiresAt: Date.now() + 60_000};
const first: Recording = {id: '00000000-0000-4000-8000-000000000004', workspace_id: workspaceId,
  filename: 'a.wav', title: 'First recording', content_type: 'audio/wav', size_bytes: 44,
  duration_seconds: 1.5, sample_rate: 8000, channels: 1, codec: 'pcm_s16le', format: 'wav',
  created_at: '2026-12-28T00:00:00Z'};
const second: Recording = {...first, id: '00000000-0000-4000-8000-000000000005', title: 'Second recording'};
const records = [first, second];
const versionA = '00000000-0000-4000-8000-000000000006';
const versionB = '00000000-0000-4000-8000-000000000007';
const original: VersionAnnotation = {id: 'aaaaaaaa-0000-4000-8000-000000000001',
  previous_id: null, kind: 'milestone', at_ms: 250, text: 'Original milestone'};
const revised: VersionAnnotation = {...original, id: 'aaaaaaaa-0000-4000-8000-000000000002',
  previous_id: original.id, at_ms: 1500, text: 'Revised milestone'};
const workspacePath = '/api/workspaces/' + workspaceId;
const projectPath = workspacePath + '/projects';
const ideasPath = projectPath + '/' + project.id + '/ideas';
const versionsPath = ideasPath + '/' + idea.id + '/versions';
const pathA = versionsPath + '/' + versionA + '/annotations';
const pathB = versionsPath + '/' + versionB + '/annotations';
const config = {apiOrigin: 'https://api.test', supabaseOrigin: 'https://auth.test', publishableKey: 'sb_publishable_test'};
const response = (value: unknown, status = 200) => Response.json(value, {status});
const click = (name: string) => fireEvent.click(screen.getByRole('button', {name}));
const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), {target: {value}});
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', {name});

type Send = (url: string, init: RequestInit) => Response | Promise<Response>;

function setup(annotation: Send) {
  const send = vi.fn(async (url: string, init: RequestInit) => {
    const path = new URL(url).pathname;
    if (path === projectPath) return response([project]);
    if (path === ideasPath) return response([idea]);
    if (path === versionsPath) return response({versions: [
      {version_id: versionA, recording_id: first.id}, {version_id: versionB, recording_id: second.id},
    ], links: []});
    return annotation(url, init);
  });
  const client = makeClient(config, send);
  const onExpired = vi.fn();
  const props = {client, session, workspaceId, records, onExpired};
  return {...render(<GraphPanel {...props} />), props, send, onExpired};
}

async function chooseVersion(id = versionA) {
  click('Load projects');
  await screen.findByLabelText('Graph project');
  change('Graph project', project.id);
  await screen.findByLabelText('Graph idea');
  change('Graph idea', idea.id);
  await screen.findByLabelText('Version for annotations');
  change('Version for annotations', id);
}

afterEach(cleanup);

describe('version annotations through the graph and HTTP client', () => {
  it('loads on request and adds notes and milestone revisions only after confirmation', async () => {
    const note: VersionAnnotation = {id: 'aaaaaaaa-0000-4000-8000-000000000003',
      previous_id: null, kind: 'note', at_ms: 0, text: 'New note'};
    let finish!: (value: Response) => void;
    const handle = vi.fn((_url: string, init: RequestInit) => {
      if (init.method === 'GET') return response([original]);
      if (JSON.parse(String(init.body)).previous_id === null) return response(note, 201);
      return new Promise<Response>(resolve => {finish = resolve;});
    });
    setup(handle);
    await chooseVersion();
    expect(handle).not.toHaveBeenCalled();
    click('Load annotations');
    expect(await screen.findByText(original.text)).toBeTruthy();
    expect(screen.getByText('Milestone at 0.250 s')).toBeTruthy();
    expect(handle).toHaveBeenNthCalledWith(1, config.apiOrigin + pathA, expect.objectContaining({
      method: 'GET', cache: 'no-store', credentials: 'omit',
      headers: {Authorization: 'Bearer ' + session.accessToken, Accept: 'application/json'},
    }));
    change('Annotation text', '  New note  ');
    change('Time in seconds', '1.501');
    expect(button('Add annotation').disabled).toBe(true);
    change('Time in seconds', '0');
    click('Add annotation');
    expect(await screen.findByText(note.text)).toBeTruthy();

    click('Revise entry 1');
    expect(screen.getByLabelText<HTMLSelectElement>('Annotation kind').disabled).toBe(true);
    expect(screen.getByLabelText<HTMLInputElement>('Annotation text').value).toBe(original.text);
    change('Time in seconds', '1.500');
    change('Annotation text', '  Revised milestone  ');
    click('Save revision');
    expect(button('Save revision').disabled).toBe(true);
    expect(screen.queryByText(revised.text)).toBeNull();
    expect(handle).toHaveBeenCalledTimes(3);
    expect(handle).toHaveBeenLastCalledWith(config.apiOrigin + pathA, expect.objectContaining({
      method: 'POST', body: JSON.stringify({
        previous_id: original.id, at_ms: 1500, kind: 'milestone', text: revised.text,
      }),
    }));
    await act(async () => {finish(response(revised, 201));});
    const history = within(screen.getByRole('list', {name: 'Annotation history'}));
    expect(history.getByText(original.text)).toBeTruthy();
    expect(history.getByText(note.text)).toBeTruthy();
    expect(history.getByText(revised.text)).toBeTruthy();
    expect(history.getByText('Revision of entry 1')).toBeTruthy();
    expect(history.queryByRole('button', {name: 'Revise entry 1'})).toBeNull();
    expect(history.getByRole('button', {name: 'Revise entry 3'})).toBeTruthy();
  });

  it('aborts private requests on version switch and library refresh and discards late responses', async () => {
    let finish!: (value: Response) => void;
    const handle = vi.fn<Send>((url) => {
      if (url.endsWith(pathA)) return response([original]);
      return new Promise<Response>(resolve => {finish = resolve;});
    });
    const {props, rerender} = setup(handle);
    await chooseVersion();
    click('Load annotations');
    await screen.findByText(original.text);
    change('Version for annotations', versionB);
    expect(screen.queryByText(original.text)).toBeNull();
    expect(screen.queryByLabelText('Annotation text')).toBeNull();
    click('Load annotations');
    expect(handle).toHaveBeenLastCalledWith(config.apiOrigin + pathB, expect.any(Object));
    const pending = handle.mock.calls[1][1].signal!;
    rerender(<GraphPanel {...props} records={[...records]} />);
    expect(pending.aborted).toBe(true);
    await act(async () => {finish(response([original]));});
    expect(screen.queryByText(original.text)).toBeNull();
    expect(screen.queryByRole('button', {name: 'Load annotations'})).toBeNull();
  });

  it('clears private history after a denied mutation and keeps graph selection available', async () => {
    const handle = vi.fn<Send>((_url, init) => init.method === 'GET' ? response([original]) :
      response({detail: 'Private authorization failure'}, 403));
    setup(handle);
    await chooseVersion();
    click('Load annotations');
    await screen.findByText(original.text);
    change('Annotation text', 'New entry');
    click('Add annotation');
    expect(await screen.findByRole('alert')).toHaveProperty('textContent',
      'This annotation history or action is unavailable for the selected version.');
    expect(screen.queryByText(original.text)).toBeNull();
    expect(screen.queryByLabelText('Annotation text')).toBeNull();
    expect(screen.getByLabelText('Version for annotations')).toBeTruthy();
    expect(screen.queryByText('Private authorization failure')).toBeNull();
    expect(handle).toHaveBeenCalledTimes(2);
  });

  it('expires the session on authentication failure', async () => {
    const {onExpired} = setup(() => response(null, 401));
    await chooseVersion();
    click('Load annotations');
    await waitFor(() => expect(onExpired).toHaveBeenCalledTimes(1));
    expect(screen.queryByLabelText('Annotation text')).toBeNull();
  });

  it('withholds out-of-duration server entries and the edit form', async () => {
    setup(() => response([{...original, at_ms: 1501}]));
    await chooseVersion();
    click('Load annotations');
    expect(await screen.findByRole('alert')).toHaveProperty('textContent',
      'Annotation history is unavailable. Try loading it again.');
    expect(screen.queryByText(original.text)).toBeNull();
    expect(screen.queryByLabelText('Annotation text')).toBeNull();
  });
});

describe('annotation HTTP response validation', () => {
  it.each([
    ['unexpected fields', [{...original, private_debug: 'server detail'}]],
    ['case-folded duplicates', [original, {...original, id: original.id.toUpperCase()}]],
    ['missing previous entry', [revised]],
    ['child before parent', [revised, original]],
    ['multiple successors', [original, revised, {...revised, id: versionB}]],
    ['changed kind', [original, {...revised, kind: 'note'}]],
    ['invalid kind', [{...original, kind: 'preferred'}]],
    ['non-integer time', [{...original, at_ms: 0.1}]],
    ['timestamp beyond limit', [{...original, at_ms: 300001}]],
    ['control characters', [{...original, text: 'annotation\ttext'}]],
    ['untrimmed text', [{...original, text: ' spaced '}]],
    ['overlong text', [{...original, text: '🟡'.repeat(501)}]],
    ['out-of-bound list', Array.from({length: 65}, (_, index) => ({
      ...original, id: 'aaaaaaaa-0000-4000-8000-' + String(index).padStart(12, '0'),
    }))],
  ])('rejects %s', async (_issue, rows) => {
    const client = makeClient(config, vi.fn(async () => response(rows)));
    await expect(client.listAnnotations(session, workspaceId, project.id, idea.id, versionA))
      .rejects.toMatchObject({code: 'unavailable'});
  });

  it('requires a 201 and an exact echo of the submitted annotation', async () => {
    const draft: AnnotationDraft = {previous_id: original.id, at_ms: 1500, kind: 'milestone', text: revised.text};
    const send = vi.fn().mockResolvedValueOnce(response(revised, 200))
      .mockResolvedValueOnce(response({...revised, at_ms: 1000}, 201))
      .mockResolvedValueOnce(response({...revised, id: original.id}, 201))
      .mockResolvedValueOnce(response(revised, 201));
    const client = makeClient(config, send);
    const append = () => client.appendAnnotation(session, workspaceId, project.id, idea.id, versionA, draft);
    await expect(append()).rejects.toMatchObject({code: 'unavailable'});
    await expect(append()).rejects.toMatchObject({code: 'unavailable'});
    await expect(append()).rejects.toMatchObject({code: 'unavailable'});
    await expect(append()).resolves.toEqual(revised);
  });
});
