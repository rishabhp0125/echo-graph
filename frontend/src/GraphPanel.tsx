import { useEffect, useRef, useState } from 'react';
import { RequestError } from './api';
import type { GraphVersion, Recording, Session, Workspace } from './api';
import AnnotationPanel from './AnnotationPanel';
import type { AnnotationClient } from './AnnotationPanel';
import PreferredTakePanel from './PreferredTakePanel';
import type { PreferredTakeClient } from './PreferredTakePanel';
import VersionGraph, {versionColumns} from './VersionGraph';
import type {VersionSnapshot} from './VersionGraph';

type Named = {id: string; name: string};
type GraphClient = AnnotationClient & PreferredTakeClient & {
  listProjects(session: Session, workspace: string, signal?: AbortSignal): Promise<readonly Named[]>;
  createProject(session: Session, workspace: string, name: string, signal?: AbortSignal): Promise<Named>;
  listIdeas(session: Session, workspace: string, project: string, signal?: AbortSignal): Promise<readonly Named[]>;
  createIdea(session: Session, workspace: string, project: string, name: string, signal?: AbortSignal): Promise<Named>;
  getVersionGraph(session: Session, workspace: string, project: string, idea: string, signal?: AbortSignal): Promise<VersionSnapshot>;
  addVersion(session: Session, workspace: string, project: string, idea: string, recording: string, signal?: AbortSignal): Promise<GraphVersion>;
  linkVersions(session: Session, workspace: string, project: string, idea: string, parent: string, child: string, signal?: AbortSignal): Promise<void>;
};
type Props = {client: GraphClient; session: Session; workspaceId: string; workspaceRole?: Workspace['role'];
  records: readonly Recording[]; onExpired: () => void};

function nameInput(value: string) {
  const name = value.trim();
  return !!name && [...name].length <= 120 && !name.includes('\0');
}

function ScopedGraph({client, session, workspaceId, workspaceRole, records, onExpired}: Props) {
  const [projects, setProjects] = useState<readonly Named[] | null>(null);
  const [project, setProject] = useState('');
  const [ideas, setIdeas] = useState<readonly Named[] | null>(null);
  const [idea, setIdea] = useState('');
  const [snapshot, setSnapshot] = useState<VersionSnapshot | null>(null);
  const [projectName, setProjectName] = useState('');
  const [ideaName, setIdeaName] = useState('');
  const [recordingId, setRecordingId] = useState('');
  const [parent, setParent] = useState('');
  const [child, setChild] = useState('');
  const [annotationSelection, setAnnotationSelection] = useState<{id: string; library: readonly Recording[]} | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [library, setLibrary] = useState(() => ({records, generation: 0}));
  if (library.records !== records) setLibrary({records, generation: library.generation + 1});
  const active = useRef<AbortController | null>(null);
  const current = records.filter(item => item.workspace_id === workspaceId);
  const clearGraph = () => {setSnapshot(null); setRecordingId(''); setParent(''); setChild(''); setAnnotationSelection(null);};
  const clearIdea = () => {setIdea(''); clearGraph();};
  const clearProject = () => {setProject(''); setIdeas(null); setIdeaName(''); clearIdea();};
  const clearAll = () => {setProjects(null); setProjectName(''); clearProject();};

  // Root remounts on workspace/library refresh. This also handles a new identity
  // or client independent of the parent. Requests are never retried automatically.
  useEffect(() => {
    setBusy(false); setError(''); clearAll();
    return () => {active.current?.abort(); active.current = null;};
  }, [client, session, workspaceId]);

  async function run(operation: (signal: AbortSignal) => Promise<void>, mutation = false) {
    if (active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setError(''); setBusy(true);
    try {
      await operation(controller.signal);
    } catch (err) {
      if (controller.signal.aborted) return;
      clearAll();
      if (err instanceof RequestError && err.code === 'unauthorized') onExpired();
      else setError(mutation
        ? 'Graph change could not be confirmed. Reload projects before trying again.'
        : 'Graph data is unavailable. Reload projects to try again.');
    } finally {
      if (active.current === controller) {
        active.current = null;
        if (!controller.signal.aborted) setBusy(false);
      }
    }
  }

  function loadProjects(name?: string) {
    if (active.current) return;
    clearAll();
    void run(async signal => {
      if (name !== undefined) await client.createProject(session, workspaceId, name, signal);
      if (signal.aborted) return;
      const list = await client.listProjects(session, workspaceId, signal);
      if (!signal.aborted) setProjects(list);
    }, name !== undefined);
  }

  function selectProject(id: string, name?: string) {
    if (active.current) return;
    clearProject();
    if (!projects?.some(item => item.id === id)) return;
    setProject(id);
    void run(async signal => {
      if (name !== undefined) await client.createIdea(session, workspaceId, id, name, signal);
      if (signal.aborted) return;
      const list = await client.listIdeas(session, workspaceId, id, signal);
      if (!signal.aborted) setIdeas(list);
    }, name !== undefined);
  }

  function selectIdea(id: string, change?: {recording: string} | {parent: string; child: string}) {
    if (active.current) return;
    clearIdea();
    if (!ideas?.some(item => item.id === id) || !project) return;
    setIdea(id);
    void run(async signal => {
      if (change && 'recording' in change) await client.addVersion(session, workspaceId, project, id, change.recording, signal);
      if (change && 'parent' in change) await client.linkVersions(session, workspaceId, project, id, change.parent, change.child, signal);
      if (signal.aborted) return;
      const graph = await client.getVersionGraph(session, workspaceId, project, id, signal);
      if (!signal.aborted) setSnapshot(graph);
    }, change !== undefined);
  }

  // Never show raw identifiers for graph nodes that cannot be matched to the
  // current authorized library; no optimistic edges or inferred relationships.
  const recordsById = new Map(current.map(item => [item.id, item]));
  const columns = snapshot && versionColumns(snapshot);
  const unavailableRecordings = snapshot && columns && snapshot.versions.some(node => !recordsById.has(node.recording_id));
  const validGraph = columns && !unavailableRecordings ? snapshot : null;
  const linkedRecordings = new Map(validGraph?.versions.map(node => [node.version_id, recordsById.get(node.recording_id)!]));
  const nodes = [...linkedRecordings.keys()].sort();
  const annotationVersion = annotationSelection?.library === records ? annotationSelection.id : '';
  const annotationRecording = linkedRecordings.get(annotationVersion);
  const nodeTexts = new Map(nodes.map((id, index) => {
    const {title, filename} = linkedRecordings.get(id)!;
    return [id, {number: index + 1, title, filename}];
  }));
  const labelFor = (id: string) => {
    const {number, title, filename} = nodeTexts.get(id)!;
    return `Node ${number}: ${title} — ${filename}`;
  };
  const presentRecordings = new Set(validGraph?.versions.map(node => node.recording_id));
  const available = validGraph ? current.filter(item => !presentRecordings.has(item.id)) : [];
  const canLink = !!validGraph && parent !== child && nodeTexts.has(parent) && nodeTexts.has(child)
    && !validGraph.links.some(link => link.parent_id === parent && link.child_id === child);
  // Older workspace responses omit the role. The API still authorizes each write.
  const canEditPreferredTake = workspaceRole !== 'viewer' && workspaceRole !== 'contributor';

  return <section aria-labelledby="manual-graph-heading">
    <h3 id="manual-graph-heading">Manual version history</h3>
    <p>Requires the graph-enabled environment. Group authorized recordings into projects and ideas, then explicitly connect versions. Links do not edit audio or imply musical similarity.</p>
    <button type="button" className="secondary" disabled={busy} onClick={() => loadProjects()}>Load projects</button>
    {projects && <>
      <label>Graph project<select value={project} disabled={busy} onChange={event => selectProject(event.target.value)}>
        <option value="">Choose a project</option>
        {projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <form onSubmit={event => {event.preventDefault(); if (!busy && nameInput(projectName)) loadProjects(projectName.trim());}}>
        <label>New project name<input required maxLength={120} value={projectName} disabled={busy} onChange={event => setProjectName(event.target.value)} /></label>
        <button type="submit" disabled={busy || !nameInput(projectName)}>Create project</button>
      </form>
    </>}
    {project && ideas && <>
      <label>Graph idea<select value={idea} disabled={busy} onChange={event => selectIdea(event.target.value)}>
        <option value="">Choose an idea</option>
        {ideas.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      <form onSubmit={event => {event.preventDefault(); if (!busy && nameInput(ideaName)) selectProject(project, ideaName.trim());}}>
        <label>New idea name<input required maxLength={120} value={ideaName} disabled={busy} onChange={event => setIdeaName(event.target.value)} /></label>
        <button type="submit" disabled={busy || !nameInput(ideaName)}>Create idea</button>
      </form>
    </>}
    {idea && <button type="button" className="secondary" disabled={busy} onClick={() => selectIdea(idea)}>Refresh version graph</button>}
    {snapshot && !validGraph && <p role="alert">{unavailableRecordings
      ? 'Graph includes recordings unavailable in the current library. Refresh recordings before continuing.'
      : 'Graph structure is unavailable. Refresh the version graph to try again.'}</p>}
    {validGraph && <>
      {nodes.length > 0 && <VersionGraph columns={columns!} links={validGraph.links} textFor={id => nodeTexts.get(id)!} />}
      <h4>Version nodes</h4>
      {nodes.length ? <ul className="recording-list">{nodes.map(id =>
        <li key={id}>{labelFor(id)}</li>)}</ul> : <p>No versions yet.</p>}
      <PreferredTakePanel key={`${library.generation}:${workspaceRole}`} client={client} session={session}
        workspaceId={workspaceId} projectId={project} ideaId={idea} versionIds={nodes} labelFor={labelFor}
        canEdit={canEditPreferredTake} onExpired={onExpired} />
      <h4>Manual parent → child links</h4>
      {validGraph.links.length ? <ul className="version-graph-link-list">{validGraph.links.map(link =>
        <li key={link.parent_id + ':' + link.child_id}>{labelFor(link.parent_id)} → {labelFor(link.child_id)}</li>)}</ul> : <p>No manual links yet.</p>}
      <label>Recording for version<select disabled={busy} value={recordingId} onChange={event => setRecordingId(event.target.value)}>
        <option value="">Choose a recording</option>{available.map(item =>
          <option key={item.id} value={item.id}>{item.title} — {item.filename}</option>)}
      </select></label>
      <button type="button" disabled={busy || !available.some(item => item.id === recordingId)}
        onClick={() => selectIdea(idea, {recording: recordingId})}>Add recording as version</button>
      <label>Parent version<select disabled={busy} value={parent} onChange={event => setParent(event.target.value)}>
        <option value="">Choose parent</option>{nodes.map(id =>
          <option key={id} value={id}>{labelFor(id)}</option>)}
      </select></label>
      <label>Child version<select disabled={busy} value={child} onChange={event => setChild(event.target.value)}>
        <option value="">Choose child</option>{nodes.map(id =>
          <option key={id} value={id}>{labelFor(id)}</option>)}
      </select></label>
      <button type="button" disabled={busy || !canLink} onClick={() => selectIdea(idea, {parent, child})}>Create manual link</button>
      {nodes.length > 0 && <section aria-labelledby="version-annotations-heading">
        <h4 id="version-annotations-heading">Time-aligned notes and milestones</h4>
        <label>Version for annotations<select value={annotationVersion} disabled={busy}
          onChange={event => setAnnotationSelection({id: event.target.value, library: records})}>
          <option value="">Choose a version</option>
          {nodes.map(id => <option key={id} value={id}>{labelFor(id)}</option>)}
        </select></label>
        {annotationRecording && <AnnotationPanel key={annotationVersion} client={client} session={session}
          workspaceId={workspaceId} projectId={project} ideaId={idea} versionId={annotationVersion}
          maxMs={Math.floor(annotationRecording.duration_seconds * 1000)} onExpired={onExpired} />}
      </section>}
    </>}
    {busy && <p role="status">Graph request in progress…</p>}
    {error && <p role="alert" className="error">{error}</p>}
  </section>;
}

export default function GraphPanel(props: Props) {
  // Remount for identity changes even if a fresh session has the same expiry.
  // The key contains only an internal counter, never an access token.
  const [scope, setScope] = useState(() => ({client: props.client, session: props.session,
    workspace: props.workspaceId, generation: 0}));
  if (scope.client !== props.client || scope.session !== props.session || scope.workspace !== props.workspaceId) {
    setScope({client: props.client, session: props.session, workspace: props.workspaceId, generation: scope.generation + 1});
  }
  return <ScopedGraph key={scope.generation} {...props} />;
}
